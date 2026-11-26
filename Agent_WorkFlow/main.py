"""End-to-end turn pipeline and CLI entrypoint for the SquadChat Agent Service."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Sequence
from urllib.parse import urlparse

from agents.base import BaseAgent
from agents.product import ProductAgent
from agents.qa import QAAgent
from agents.techlead import TechLeadAgent
from contracts.validator import validate_decision_input, validate_decision_output
from llm.client import LLMClient
from orchestrator.config import get_thresholds
from orchestrator.cooldown import BoundedDedupeCache, CooldownTracker, SingleInstanceLock
from orchestrator.embeddings import EmbedderProtocol, get_embedder
from orchestrator.policy import PolicyEngine
from squad_loader import load_io, load_logging
from tools.github_tool import register_github_read_only_tools
from tools.mcp_client import register_mcp_read_only_tools
from tools.registry import ToolRegistry

LocalScenarioSource = load_io("local_source").LocalScenarioSource
_listener_mod = load_io("supabase_listener")
SupabaseListener = _listener_mod.SupabaseListener
parse_squad_ids = _listener_mod.parse_squad_ids
_writer_mod = load_io("supabase_writer")
SupabaseWriter = _writer_mod.SupabaseWriter
WriteRefusedError = _writer_mod.WriteRefusedError
ShadowLogger = load_logging("shadow_log").ShadowLogger

logger = logging.getLogger("squadchat.main")


class ProductionRefBlockedError(RuntimeError):
    """Raised when --live targets a Supabase host/ref listed in PRODUCTION_PROJECT_REFS."""


def extract_supabase_host_and_ref(supabase_url: str) -> tuple[str, str]:
    """Return (hostname, project_ref) from SUPABASE_URL without leaking credentials."""
    parsed = urlparse((supabase_url or "").strip())
    host = (parsed.hostname or parsed.netloc or "").strip().lower()
    ref = host.split(".")[0] if "." in host else host
    return host, ref


def check_production_denylist(
    supabase_url: str,
    denylist_raw: str | None = None,
) -> tuple[str, str]:
    """Refuse live startup if SUPABASE_URL host or project_ref matches PRODUCTION_PROJECT_REFS."""
    host, ref = extract_supabase_host_and_ref(supabase_url)
    raw = os.getenv("PRODUCTION_PROJECT_REFS", "") if denylist_raw is None else denylist_raw
    denied = {item.strip().lower() for item in raw.split(",") if item.strip()}
    if denied and (host in denied or ref in denied):
        raise ProductionRefBlockedError(
            f"Refusing live startup: Supabase host '{host}' matches PRODUCTION_PROJECT_REFS denylist"
        )
    return host, ref


def format_live_startup_banner(
    *,
    supabase_host: str,
    dry_run: bool,
    allow_write: bool,
    llm_provider: str,
    fallback_order: Sequence[str],
    from_start: bool,
    squad_ids: Sequence[str],
    recent_history_limit: int,
    poll_interval_sec: float,
) -> str:
    """Format non-secret live startup banner (never prints keys or tokens)."""
    squads_label = ",".join(squad_ids) if squad_ids else "ALL"
    return (
        "SquadChat Agent Service [--live]\n"
        f"  supabase_host        : {supabase_host or '(unset)'}\n"
        f"  DRY_RUN              : {str(dry_run).lower()}\n"
        f"  ALLOW_SUPABASE_WRITE : {str(allow_write).lower()}\n"
        f"  llm_provider         : {llm_provider} (fallback={','.join(fallback_order)})\n"
        f"  from_start           : {str(from_start).lower()}\n"
        f"  squad_ids            : {squads_label}\n"
        f"  recent_history_limit : {recent_history_limit}\n"
        f"  poll_interval_sec    : {poll_interval_sec}"
    )


def build_default_tool_registry() -> ToolRegistry:
    reg = ToolRegistry()
    register_github_read_only_tools(reg)
    register_mcp_read_only_tools(reg)
    return reg


def build_default_agents(
    *,
    llm_client: LLMClient | None = None,
    tools: ToolRegistry | None = None,
) -> dict[str, BaseAgent]:
    llm = llm_client or LLMClient()
    reg = tools or build_default_tool_registry()
    agents: tuple[BaseAgent, ...] = (
        TechLeadAgent(llm_client=llm, tools=reg),
        QAAgent(llm_client=llm, tools=reg),
        ProductAgent(llm_client=llm, tools=reg),
    )
    return {agent.agent_id: agent for agent in agents}


class AgentServicePipeline:
    """Full turn-taking pipeline: validate -> policy -> LLM agent reply -> validate -> shadow log."""

    def __init__(
        self,
        *,
        embedder: EmbedderProtocol | None = None,
        llm_client: LLMClient | None = None,
        shadow_logger: ShadowLogger | None = None,
        writer: Any | None = None,
        dedupe_cache: BoundedDedupeCache | None = None,
        cooldown_tracker: CooldownTracker | None = None,
    ) -> None:
        self.embedder = embedder or get_embedder()
        self.llm_client = llm_client or LLMClient()
        self.policy = PolicyEngine(
            embedder=self.embedder,
            dedupe_cache=dedupe_cache,
            cooldown_tracker=cooldown_tracker,
        )
        self.tools = build_default_tool_registry()
        self.agents = build_default_agents(llm_client=self.llm_client, tools=self.tools)
        self.shadow_logger = shadow_logger
        self.writer = writer

    def _resolve_agent(self, agent_cfg: Mapping[str, Any]) -> BaseAgent | None:
        aid = str(agent_cfg.get("id", ""))
        existing = self.agents.get(aid)
        if existing is not None:
            return BaseAgent(
                profile={**existing.profile, **agent_cfg},
                system_prompt=existing.base_prompt,
                llm_client=self.llm_client,
                tools=self.tools,
            )
        return None

    def process_turn(
        self,
        payload: dict[str, Any],
        *,
        now: float | None = None,
        write_to_io: bool = False,
        fetch_newer_messages: Callable[[str, str], Sequence[Mapping[str, Any]]] | None = None,
        wait_sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        validate_decision_input(payload)

        if fetch_newer_messages is not None:
            policy_out = asyncio.run(
                self.policy.decide_with_wait(
                    payload,
                    fetch_newer_messages=fetch_newer_messages,
                    sleep_fn=wait_sleep_fn,
                    now=now,
                )
            )
        else:
            policy_out = self.policy.decide(payload, now=now)

        agent_cfgs = {a["id"]: a for a in payload.get("agents", []) if a.get("enabled", True)}
        replies: list[dict[str, Any]] = []
        active_provider = self.llm_client.fallback_order[0]
        last_run_id: str | None = None
        can_write_runs = write_to_io and self.writer is not None and hasattr(self.writer, "create_agent_run")

        decisions = list(policy_out["decisions"])
        for dec in decisions:
            if dec["mode"] == "none":
                continue
            aid = dec["agent"]
            cfg = agent_cfgs.get(aid, {"id": aid, "name": aid, "role": "Specialist", "verbosity": "concise"})
            runner = self._resolve_agent(cfg)
            if runner is None:
                continue

            run_id: str | None = None
            attempt_started = time.perf_counter()
            if can_write_runs:
                run_res = self.writer.create_agent_run(
                    squad_id=payload["squad_id"],
                    trigger_message_id=payload["message"]["id"],
                    agent_id=aid,
                    mode=dec["mode"],
                    status="queued",
                    reason_code=dec.get("reason"),
                    llm_provider=active_provider,
                )
                run_id = run_res.record_id
                last_run_id = run_id
                self.writer.update_agent_run(run_id, status="thinking")

            try:
                resp = runner.respond(payload["message"], payload.get("recent", ()), dec)
            except Exception as exc:
                if can_write_runs and run_id is not None:
                    attempt_ms = round((time.perf_counter() - attempt_started) * 1000.0, 3)
                    self.writer.update_agent_run(
                        run_id,
                        status="failed",
                        error_code=type(exc).__name__,
                        latency_ms=attempt_ms,
                    )
                raise

            meta = getattr(self.llm_client, "last_call_meta", None)
            used_provider = meta.provider_used if meta is not None else active_provider
            attempt_ms = round((time.perf_counter() - attempt_started) * 1000.0, 3)

            if resp.passed:
                dec["mode"] = "none"
                dec["reason"] = f"{dec['reason']}; agent_passed"
                dec["is_lead"] = False
                if can_write_runs and run_id is not None:
                    self.writer.update_agent_run(
                        run_id,
                        status="silenced",
                        mode="none",
                        reason_code=dec["reason"],
                        latency_ms=attempt_ms,
                        llm_provider=used_provider,
                    )
                continue

            reply_item = {
                "agent": resp.agent_id,
                "mode": resp.mode,
                "text": resp.text,
                "reply_to_message_id": resp.reply_to_message_id,
                "reaction_emoji": resp.reaction_emoji,
                "client_message_id": resp.client_message_id,
            }
            replies.append(reply_item)

            if write_to_io and self.writer is not None:
                try:
                    write_res = self.writer.write_reply(
                        squad_id=payload["squad_id"],
                        agent_id=resp.agent_id,
                        agent_name=runner.display_name,
                        agent_role=str(runner.profile.get("role", runner.display_name)),
                        agent_type=resp.mode,
                        text=resp.text,
                        trigger_message=payload["message"],
                    )
                except Exception as exc:
                    if can_write_runs and run_id is not None:
                        self.writer.update_agent_run(
                            run_id,
                            status="failed",
                            error_code=type(exc).__name__,
                            latency_ms=round((time.perf_counter() - attempt_started) * 1000.0, 3),
                            llm_provider=used_provider,
                        )
                    raise
                if can_write_runs and run_id is not None:
                    self.writer.update_agent_run(
                        run_id,
                        status="replied",
                        mode=resp.mode,
                        reason_code=dec.get("reason"),
                        latency_ms=round((time.perf_counter() - attempt_started) * 1000.0, 3),
                        llm_provider=used_provider,
                        reply_message_id=write_res.message_id,
                    )

        total_ms = round((time.perf_counter() - started) * 1000.0, 3)
        output: dict[str, Any] = {
            "squad_id": payload["squad_id"],
            "message_id": payload["message"]["id"],
            "decisions": decisions,
            "replies": replies,
            "silenced": len(replies) == 0,
            "latency_ms": total_ms,
        }
        if "trace_id" in payload:
            output["trace_id"] = payload["trace_id"]

        validate_decision_output(output)

        lead = next((d for d in decisions if d.get("is_lead") and d["mode"] != "none"), None)
        primary = lead or (decisions[0] if decisions else None)
        shadow_intent = primary.get("intent") if primary else "unknown"
        shadow_scores = {
            "confidence": primary.get("confidence", 0.0) if primary else 0.0,
            "decisions_count": len(decisions),
            "replies_count": len(replies),
        }
        shadow_mode = primary.get("mode", "none") if primary else "none"
        shadow_agent = primary.get("agent") if lead else None
        shadow_reason = primary.get("reason", "silenced") if primary else "no_agents"

        # Record a silenced/cancelled agent_runs row when policy silenced all agents in live/IO mode
        if can_write_runs and last_run_id is None and primary is not None and primary.get("agent"):
            terminal_status = "cancelled" if primary.get("rule_hit") == "human_answered_during_wait" else "silenced"
            run_res = self.writer.create_agent_run(
                squad_id=payload["squad_id"],
                trigger_message_id=payload["message"]["id"],
                agent_id=str(primary["agent"]),
                mode="none",
                status="queued",
                reason_code=shadow_reason,
                llm_provider="none",
            )
            last_run_id = run_res.record_id
            self.writer.update_agent_run(
                last_run_id,
                status=terminal_status,
                mode="none",
                reason_code=shadow_reason,
                latency_ms=total_ms,
                llm_provider="none",
            )

        if self.shadow_logger is not None:
            self.shadow_logger.log_decision(
                message_id=payload["message"]["id"],
                squad_id=payload["squad_id"],
                message_text=payload["message"].get("text"),
                intent=shadow_intent,
                scores=shadow_scores,
                chosen_mode=shadow_mode,
                agent=shadow_agent,
                reason=shadow_reason,
                latency_ms=total_ms,
            )

        if write_to_io and self.writer is not None and hasattr(self.writer, "write_shadow_log"):
            self.writer.write_shadow_log(
                message_id=payload["message"]["id"],
                squad_id=payload["squad_id"],
                message_text=payload["message"].get("text"),
                intent=shadow_intent,
                scores=shadow_scores,
                chosen_mode=shadow_mode,
                agent_id=shadow_agent,
                reason=shadow_reason,
                latency_ms=total_ms,
                run_id=last_run_id,
                rule_hit=primary.get("rule_hit") if primary else None,
                confidence=primary.get("confidence") if primary else None,
                urgency=primary.get("urgency") if primary else None,
                trace_id=payload.get("trace_id"),
            )

        return output


def format_turn_console_view(
    scenario_id: str,
    message_text: str | None,
    output: Mapping[str, Any],
) -> str:
    """Format a single turn's scenario id, message, decision, and reply/(silent) for console stdout only."""
    decisions = output.get("decisions") or []
    lead = next((d for d in decisions if d.get("is_lead") and d.get("mode") != "none"), None)
    primary = lead
    if primary is None and decisions:
        # When silenced, prefer the decision carrying the actionable reason (e.g. cooldown over 'other_agent_explicitly_mentioned')
        primary = next(
            (d for d in decisions if d.get("reason") != "other_agent_explicitly_mentioned"),
            decisions[0],
        )

    mode = primary.get("mode", "none") if primary else "none"
    agent = primary.get("agent") if (primary and primary.get("mode") != "none") else "none"
    reason = primary.get("reason", "silenced") if primary else "no_agents"

    replies = output.get("replies") or []
    if replies:
        reply_str = " | ".join(f"[{r['agent']}] {r['text']}" for r in replies)
    else:
        reply_str = "(silent)"

    return (
        f"[{scenario_id}]\n"
        f"  message : {message_text or ''}\n"
        f"  decision: mode={mode} agent={agent} reason={reason}\n"
        f"  reply   : {reply_str}"
    )


def evaluate_turn(
    payload: dict[str, Any],
    *,
    pipeline: AgentServicePipeline | None = None,
) -> dict[str, Any]:
    """Convenience entrypoint validating input, evaluating policy + agents, and validating output."""
    active = pipeline or AgentServicePipeline()
    return active.process_turn(payload)


def run_live_loop(
    *,
    listener: SupabaseListener,
    pipeline: AgentServicePipeline,
    show_replies: bool = False,
    from_start: bool = False,
    max_polls: int | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    wait_sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    print_fn: Callable[[str], None] = print,
) -> dict[str, int]:
    """Poll Supabase messages and process human turns until max_polls or Ctrl+C."""
    writer = pipeline.writer
    dry_run = bool(getattr(writer, "dry_run", True))
    allow_write = bool(getattr(writer, "allow_write", False))
    host, _ = check_production_denylist(listener.supabase_url)

    print_fn(
        format_live_startup_banner(
            supabase_host=host,
            dry_run=dry_run,
            allow_write=allow_write,
            llm_provider=pipeline.llm_client.fallback_order[0],
            fallback_order=pipeline.llm_client.fallback_order,
            from_start=from_start,
            squad_ids=listener.squad_ids,
            recent_history_limit=listener.recent_history_limit,
            poll_interval_sec=listener.poll_interval_sec,
        )
    )

    polls = 0
    processed_turns = 0
    replies_sent = 0
    silenced_turns = 0
    errors = 0

    try:
        while max_polls is None or polls < max_polls:
            polls += 1
            turns = listener.fetch_turns_with_backoff()
            for turn in turns:
                msg = turn["message"]
                trigger_created_at = str(msg["created_at"])
                try:
                    res = pipeline.process_turn(
                        turn,
                        write_to_io=True,
                        fetch_newer_messages=lambda sid, _mid, ts=trigger_created_at: listener.fetch_messages_after(
                            sid,
                            after_created_at=ts,
                        ),
                        wait_sleep_fn=wait_sleep_fn,
                    )
                except (WriteRefusedError, ProductionRefBlockedError):
                    raise
                except Exception as exc:
                    errors += 1
                    logger.warning(
                        "live_turn_failed squad_id=%s message_id=%s err=%s",
                        turn["squad_id"],
                        msg["id"],
                        type(exc).__name__,
                    )
                    continue

                processed_turns += 1
                if res["silenced"]:
                    silenced_turns += 1
                else:
                    replies_sent += len(res["replies"])
                if show_replies:
                    label = f"{turn['squad_id']}:{msg['id']}"
                    print_fn(format_turn_console_view(label, msg.get("text"), res))

            if max_polls is not None and polls >= max_polls:
                break
            sleep_fn(listener.poll_interval_sec)
    except KeyboardInterrupt:
        print_fn("Interrupted (Ctrl+C); shutting down live loop cleanly.")

    return {
        "polls": polls,
        "turns": processed_turns,
        "replies": replies_sent,
        "silenced": silenced_turns,
        "errors": errors,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SquadChat Agent Service CLI")
    parser.add_argument("--eval-json", action="store_true", help="Evaluate single decision_input JSON from stdin")
    parser.add_argument("--replay", type=Path, help="Replay local scenario JSON file with DRY_RUN writer & shadow log")
    parser.add_argument("--live", action="store_true", help="Run live polling loop against Supabase messages")
    parser.add_argument(
        "--from-start",
        action="store_true",
        help="With --live, start polling from earliest message instead of current UTC timestamp",
    )
    parser.add_argument(
        "--squad-ids",
        type=str,
        default=None,
        help="Optional comma-separated squad IDs filter (overrides SQUAD_IDS env)",
    )
    parser.add_argument(
        "--recent-limit",
        type=int,
        default=None,
        help="Recent messages per squad window (overrides RECENT_HISTORY_LIMIT env)",
    )
    parser.add_argument(
        "--max-polls",
        type=int,
        default=None,
        help="Optional maximum poll iterations in --live mode (default: unlimited until Ctrl+C)",
    )
    parser.add_argument("--shadow-log", type=Path, default=None, help="Optional shadow log JSONL path")
    parser.add_argument("--lock-file", type=Path, default=None, help="Override single-instance lock file path")
    parser.add_argument(
        "--show-replies",
        action="store_true",
        help="Print scenario id, message, decision, and reply/(silent) to console stdout only",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    root = Path(__file__).resolve().parent
    if args.eval_json:
        raw = json.load(sys.stdin)
        result = evaluate_turn(raw)
        print(json.dumps(result, ensure_ascii=False))
        return 0

    if args.replay is not None:
        with SingleInstanceLock(args.lock_file):
            shadow = ShadowLogger(log_path=args.shadow_log) if args.shadow_log else ShadowLogger()
            writer = SupabaseWriter()  # DRY_RUN=true by default
            pipeline = AgentServicePipeline(shadow_logger=shadow, writer=writer)
            active_provider = pipeline.llm_client.fallback_order[0]
            records = LocalScenarioSource(args.replay).fetch_turn_records()
            if args.show_replies:
                print(
                    f"Active LLM provider: {active_provider} "
                    f"(fallback_order={','.join(pipeline.llm_client.fallback_order)})"
                )
            results: list[dict[str, Any]] = []
            for rec in records:
                res = pipeline.process_turn(rec.turn, write_to_io=True)
                results.append(res)
                if args.show_replies:
                    print(format_turn_console_view(rec.scenario_id, rec.turn["message"].get("text"), res))
            print(
                json.dumps(
                    {
                        "turns": len(results),
                        "silenced": sum(1 for r in results if r["silenced"]),
                        "llm_provider": active_provider,
                    }
                )
            )
        return 0

    if args.live:
        thresholds = get_thresholds()
        recent_limit = thresholds.recent_history_limit if args.recent_limit is None else args.recent_limit
        squad_ids = parse_squad_ids(args.squad_ids) if args.squad_ids is not None else None
        supabase_url = os.getenv("SUPABASE_URL", "")
        check_production_denylist(supabase_url)

        with SingleInstanceLock(args.lock_file):
            shadow = ShadowLogger(log_path=args.shadow_log) if args.shadow_log else ShadowLogger()
            writer = SupabaseWriter(supabase_url=supabase_url)
            listener = SupabaseListener(
                squad_ids=squad_ids,
                supabase_url=supabase_url,
                recent_history_limit=recent_limit,
                start_from_now=not args.from_start,
                fetch_recent_from_db=True,
                load_settings_from_db=True,
            )
            pipeline = AgentServicePipeline(shadow_logger=shadow, writer=writer)
            summary = run_live_loop(
                listener=listener,
                pipeline=pipeline,
                show_replies=args.show_replies,
                from_start=args.from_start,
                max_polls=args.max_polls,
            )
            print(json.dumps(summary))
        return 0

    print(f"SquadChat Agent Service initialized at {root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
