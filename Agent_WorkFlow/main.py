"""End-to-end turn pipeline and CLI entrypoint for the SquadChat Agent Service."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from agents.base import BaseAgent
from agents.product import ProductAgent
from agents.qa import QAAgent
from agents.techlead import TechLeadAgent
from contracts.validator import validate_decision_input, validate_decision_output
from llm.client import LLMClient
from orchestrator.cooldown import BoundedDedupeCache, CooldownTracker, SingleInstanceLock
from orchestrator.embeddings import EmbedderProtocol, get_embedder
from orchestrator.policy import PolicyEngine
from squad_loader import load_io, load_logging
from tools.github_tool import register_github_read_only_tools
from tools.mcp_client import register_mcp_read_only_tools
from tools.registry import ToolRegistry

LocalScenarioSource = load_io("local_source").LocalScenarioSource
SupabaseWriter = load_io("supabase_writer").SupabaseWriter
ShadowLogger = load_logging("shadow_log").ShadowLogger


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
    ) -> dict[str, Any]:
        started = time.perf_counter()
        validate_decision_input(payload)

        policy_out = self.policy.decide(payload, now=now)
        agent_cfgs = {a["id"]: a for a in payload.get("agents", []) if a.get("enabled", True)}
        replies: list[dict[str, Any]] = []

        decisions = list(policy_out["decisions"])
        for dec in decisions:
            if dec["mode"] == "none":
                continue
            aid = dec["agent"]
            cfg = agent_cfgs.get(aid, {"id": aid, "name": aid, "role": "Specialist", "verbosity": "concise"})
            runner = self._resolve_agent(cfg)
            if runner is None:
                continue

            resp = runner.respond(payload["message"], payload.get("recent", ()), dec)
            if resp.passed:
                dec["mode"] = "none"
                dec["reason"] = f"{dec['reason']}; agent_passed"
                dec["is_lead"] = False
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
                self.writer.write_reply(
                    squad_id=payload["squad_id"],
                    agent_id=resp.agent_id,
                    agent_name=runner.display_name,
                    agent_role=str(runner.profile.get("role", runner.display_name)),
                    agent_type=resp.mode,
                    text=resp.text,
                    trigger_message=payload["message"],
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

        if self.shadow_logger is not None:
            lead = next((d for d in decisions if d.get("is_lead") and d["mode"] != "none"), None)
            primary = lead or (decisions[0] if decisions else None)
            self.shadow_logger.log_decision(
                message_id=payload["message"]["id"],
                squad_id=payload["squad_id"],
                message_text=payload["message"].get("text"),
                intent=primary.get("intent") if primary else "unknown",
                scores={
                    "confidence": primary.get("confidence", 0.0) if primary else 0.0,
                    "decisions_count": len(decisions),
                    "replies_count": len(replies),
                },
                chosen_mode=primary.get("mode", "none") if primary else "none",
                agent=primary.get("agent") if lead else None,
                reason=primary.get("reason", "silenced") if primary else "no_agents",
                latency_ms=total_ms,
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


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SquadChat Agent Service CLI")
    parser.add_argument("--eval-json", action="store_true", help="Evaluate single decision_input JSON from stdin")
    parser.add_argument("--replay", type=Path, help="Replay local scenario JSON file with DRY_RUN writer & shadow log")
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

    print(f"SquadChat Agent Service initialized at {root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
