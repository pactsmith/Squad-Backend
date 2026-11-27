"""Turn-taking policy engine combining rules, embeddings, profiles, cooldowns, and wait cancellation."""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime
from typing import Any, Awaitable, Callable, Mapping, Sequence

from contracts.validator import validate_decision_input, validate_decision_output
from orchestrator.config import OrchestratorThresholds, get_thresholds
from orchestrator.cooldown import BoundedDedupeCache, CooldownTracker
from orchestrator.embeddings import (
    DomainMatchResult,
    EmbedderProtocol,
    IntentMatchResult,
    get_embedder,
    match_agent_domains,
    match_intent,
)
from orchestrator.rules import RuleEvaluation, evaluate_rules, is_emoji_only, is_laughter_or_joke

_CRITICAL_KEYWORDS_RE = re.compile(
    r"\b(?:prod(?:uction)?|500|502|503|outage|oomkilled|deadlock|data\s*loss|security)\b",
    re.IGNORECASE,
)


def _parse_iso_ts(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def did_human_answer_during_wait(
    trigger_message: Mapping[str, Any],
    newer_messages: Sequence[Mapping[str, Any]],
) -> bool:
    """Return True if a human sent a substantive message after trigger_message (cancels agent reply)."""
    trigger_id = trigger_message.get("id")
    trigger_ts = _parse_iso_ts(trigger_message.get("created_at"))
    trigger_sender = trigger_message.get("sender_id")

    for msg in newer_messages:
        if msg.get("id") == trigger_id:
            continue
        if msg.get("is_agent") is True:
            continue

        msg_ts = _parse_iso_ts(msg.get("created_at"))
        if trigger_ts is not None and msg_ts is not None and msg_ts <= trigger_ts:
            continue

        text = (msg.get("text") or "").strip()
        if not text:
            continue
        if is_emoji_only(text) or is_laughter_or_joke(text):
            continue

        reply_to = msg.get("reply_to")
        # Direct reply by another human to the question, OR any substantive non-author human reply
        if isinstance(reply_to, Mapping) and reply_to.get("id") == trigger_id:
            return True
        if msg.get("sender_id") != trigger_sender or len(text.split()) >= 3:
            return True

    return False


def _match_triggers(text: str, triggers: Sequence[str]) -> tuple[str, ...]:
    if not text or not triggers:
        return ()
    lowered = text.lower()
    hits: list[str] = []
    for trig in triggers:
        t = trig.strip().lower()
        if not t:
            continue
        if re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", lowered):
            hits.append(trig)
    return tuple(hits)


def _derive_urgency(intent: str | None, text: str, explicit_mention: bool) -> str:
    if intent == "blocker":
        return "critical" if _CRITICAL_KEYWORDS_RE.search(text) else "high"
    if explicit_mention:
        return "medium"
    if intent in ("open_question", "followup"):
        return "medium"
    return "low"


def _resolve_speak_mode(
    *,
    explicit_mention: bool,
    default_mode: str,
    urgency: str,
) -> str:
    """Enforce spec: mentioned -> full reply (or interrupt if critical+interrupt); implicit -> suggest or react only."""
    if explicit_mention:
        if urgency == "critical" and default_mode == "interrupt":
            return "interrupt"
        return "reply"
    if default_mode == "react":
        return "react"
    return "suggest"


class PolicyEngine:
    """Stateless-friendly orchestrator policy backed by bounded dedupe & cooldown trackers."""

    def __init__(
        self,
        *,
        embedder: EmbedderProtocol | None = None,
        thresholds: OrchestratorThresholds | None = None,
        dedupe_cache: BoundedDedupeCache | None = None,
        cooldown_tracker: CooldownTracker | None = None,
    ) -> None:
        self.thresholds = thresholds or get_thresholds()
        self.embedder = embedder or get_embedder(thresholds=self.thresholds)
        self.dedupe = dedupe_cache or BoundedDedupeCache()
        self.cooldowns = cooldown_tracker or CooldownTracker()

    def _build_silent_output(
        self,
        *,
        squad_id: str,
        message_id: str,
        agents: Sequence[Mapping[str, Any]],
        reason: str,
        intent: str,
        rule_hit: str | None,
        started: float,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        decisions = [
            {
                "agent": a["id"],
                "mode": "none",
                "reason": reason,
                "confidence": 0.0,
                "urgency": "low",
                "is_lead": False,
                "wait_sec": 0.0,
                "intent": intent,
                "rule_hit": rule_hit,
            }
            for a in agents
            if a.get("enabled", True)
        ]
        if not decisions and intent in ("no_executable_agents", "unsupported_agent"):
            decisions = [
                {
                    "agent": "none",
                    "mode": "none",
                    "reason": reason,
                    "confidence": 0.0,
                    "urgency": "low",
                    "is_lead": False,
                    "wait_sec": 0.0,
                    "intent": intent,
                    "rule_hit": rule_hit,
                }
            ]
        output: dict[str, Any] = {
            "squad_id": squad_id,
            "message_id": message_id,
            "decisions": decisions,
            "replies": [],
            "silenced": True,
            "latency_ms": round((time.perf_counter() - started) * 1000.0, 3),
        }
        if trace_id:
            output["trace_id"] = trace_id
        validate_decision_output(output)
        return output

    def decide(
        self,
        payload: dict[str, Any],
        *,
        now: float | None = None,
        record_cooldown: bool = True,
    ) -> dict[str, Any]:
        """Evaluate an input payload and return a contract-validated decision output (without LLM text yet)."""
        started = time.perf_counter()
        validate_decision_input(payload)

        squad_id: str = payload["squad_id"]
        message: Mapping[str, Any] = payload["message"]
        recent: Sequence[Mapping[str, Any]] = payload.get("recent", ())
        agents: Sequence[Mapping[str, Any]] = payload.get("agents", ())
        settings: Mapping[str, Any] = payload.get("settings", {})
        trace_id: str | None = payload.get("trace_id")
        msg_id: str = message["id"]
        text: str = message.get("text") or ""

        # 1. Message-ID deduplication guard
        if self.dedupe.check_and_mark(squad_id, msg_id, now=now):
            return self._build_silent_output(
                squad_id=squad_id,
                message_id=msg_id,
                agents=agents,
                reason="Duplicate message_id ignored (idempotent guard).",
                intent="duplicate",
                rule_hit="duplicate_message_id",
                started=started,
                trace_id=trace_id,
            )

        # 2. Agent loop / depth limit guard
        is_agent = bool(message.get("is_agent", False))
        depth = int(message.get("depth") if message.get("depth") is not None else (1 if is_agent else 0))
        max_depth = min(1, int(settings.get("max_agent_depth", self.thresholds.max_agent_depth)))
        if is_agent and depth >= max_depth:
            return self._build_silent_output(
                squad_id=squad_id,
                message_id=msg_id,
                agents=agents,
                reason=f"Agent message ignored by loop/depth guard (depth={depth} >= max={max_depth}).",
                intent="agent_loop",
                rule_hit="agent_sender",
                started=started,
                trace_id=trace_id,
            )

        # 3. Empty executable agent configuration guard for explicit mentions
        if not any(a.get("enabled", True) for a in agents):
            has_mention_tokens = bool(
                re.search(r"(?<![A-Za-z0-9_.])@([A-Za-z0-9_-]+)", text)
                or message.get("mentions")
            )
            if has_mention_tokens:
                return self._build_silent_output(
                    squad_id=squad_id,
                    message_id=msg_id,
                    agents=agents,
                    reason="No executable agents are configured for this squad.",
                    intent="no_executable_agents",
                    rule_hit="no_executable_agents",
                    started=started,
                    trace_id=trace_id,
                )

        # 3b. Deterministic rules cascade
        rule_eval: RuleEvaluation = evaluate_rules(message, recent, agents)
        if rule_eval.recommended_action == "silence":
            if getattr(rule_eval, "unsupported_mentions", ()):
                target = rule_eval.unsupported_mentions[0]
                return self._build_silent_output(
                    squad_id=squad_id,
                    message_id=msg_id,
                    agents=agents,
                    reason=f"Unsupported agent mention: '@{target}' has no executable runner in this squad.",
                    intent="unsupported_agent",
                    rule_hit="unsupported_agent_mention",
                    started=started,
                    trace_id=trace_id,
                )
            return self._build_silent_output(
                squad_id=squad_id,
                message_id=msg_id,
                agents=agents,
                reason=f"Silenced by deterministic rules: {', '.join(rule_eval.matched_rules) or 'silence'}.",
                intent=rule_eval.rule_intent or ("no_action" if rule_eval.is_laughter_or_joke or rule_eval.is_emoji_only else "silence_rule"),
                rule_hit=rule_eval.matched_rules[0] if rule_eval.matched_rules else None,
                started=started,
                trace_id=trace_id,
            )

        # 4. Pre-existing human answer check in recent[] (for offline/replay timelines with newer msgs)
        if did_human_answer_during_wait(message, recent) and not rule_eval.mentioned_agents and not rule_eval.replied_to_agent:
            return self._build_silent_output(
                squad_id=squad_id,
                message_id=msg_id,
                agents=agents,
                reason="Human already answered during wait window; agent reply cancelled.",
                intent="answered_by_human",
                rule_hit="human_answered",
                started=started,
                trace_id=trace_id,
            )

        # 5. Embeddings (single shared vector per message for intent + domains)
        q_vec = self.embedder.embed([text])[0]
        intent_res: IntentMatchResult = match_intent(
            text,
            embedder=self.embedder,
            thresholds=self.thresholds,
            query_vec=q_vec,
        )
        domain_res: DomainMatchResult = match_agent_domains(
            text,
            embedder=self.embedder,
            thresholds=self.thresholds,
            query_vec=q_vec,
        )

        # Determine effective intent
        explicit_targets = set(rule_eval.mentioned_agents)
        if rule_eval.replied_to_agent:
            explicit_targets.add(rule_eval.replied_to_agent)
        has_explicit = bool(explicit_targets)

        effective_intent = rule_eval.rule_intent or intent_res.top_intent
        if not has_explicit:
            if effective_intent is None:
                return self._build_silent_output(
                    squad_id=squad_id,
                    message_id=msg_id,
                    agents=agents,
                    reason=f"Silenced by uncertainty threshold ({intent_res.silence_reason or 'uncertain'}).",
                    intent=intent_res.raw_top_intent,
                    rule_hit=None,
                    started=started,
                    trace_id=trace_id,
                )
            if effective_intent in self.thresholds.silent_intents:
                return self._build_silent_output(
                    squad_id=squad_id,
                    message_id=msg_id,
                    agents=agents,
                    reason=f"Intent '{effective_intent}' requires silence when not explicitly @mentioned.",
                    intent=effective_intent,
                    rule_hit=rule_eval.matched_rules[0] if rule_eval.matched_rules else None,
                    started=started,
                    trace_id=trace_id,
                )

        if effective_intent is None:
            effective_intent = "explicit_mention" if has_explicit else intent_res.raw_top_intent

        urgency = _derive_urgency(effective_intent, text, has_explicit)

        # Governance & quiet hours check
        allow_member_invoke = settings.get("allow_member_agent_invoking", True)
        quiet_hours = bool(settings.get("quiet_hours", False))
        if not allow_member_invoke and not has_explicit and urgency != "critical":
            return self._build_silent_output(
                squad_id=squad_id,
                message_id=msg_id,
                agents=agents,
                reason="Squad governance disables implicit agent invocation.",
                intent=effective_intent,
                rule_hit="governance_disabled",
                started=started,
                trace_id=trace_id,
            )
        if quiet_hours and not has_explicit and urgency not in ("high", "critical"):
            return self._build_silent_output(
                squad_id=squad_id,
                message_id=msg_id,
                agents=agents,
                reason="Quiet hours active; non-critical implicit message silenced.",
                intent=effective_intent,
                rule_hit="quiet_hours",
                started=started,
                trace_id=trace_id,
            )

        # 6. Evaluate each enabled agent combining relevance, need, interruption cost, and profile
        candidates: list[dict[str, Any]] = []
        rejected: dict[str, str] = {}

        domain_floor = (
            self.thresholds.fake_domain_min_score
            if self.embedder.is_fake
            else self.thresholds.domain_min_score
        )
        need_score = {
            "critical": 0.96,
            "high": 0.90,
            "medium": 0.76,
            "low": 0.45,
        }[urgency]

        for agent in agents:
            if not agent.get("enabled", True):
                continue
            aid = agent["id"]
            is_explicit_for_agent = aid in explicit_targets
            trigger_hits = _match_triggers(text, agent.get("triggers", ()))
            domain_raw = float(domain_res.agent_scores.get(aid, 0.0))

            if is_explicit_for_agent:
                relevance = 1.0
                interruption_cost = 0.10
                confidence = 0.96
            else:
                if has_explicit:
                    # Another agent was explicitly tagged; unmentioned agents stay quiet
                    rejected[aid] = "other_agent_explicitly_mentioned"
                    continue

                domain_norm = max(0.0, min(1.0, (domain_raw - (domain_floor - 0.12)) / 0.20))
                trigger_boost = min(0.35, 0.22 * len(trigger_hits))
                is_followup_target = rule_eval.followup_target_agent == aid
                relevance = min(
                    1.0,
                    max(
                        domain_norm,
                        0.78 if is_followup_target else (0.35 if trigger_hits else 0.0),
                    )
                    + (0.20 if trigger_hits else 0.0),
                )
                interruption_cost = 0.20 if urgency in ("high", "critical") else (0.25 if is_followup_target else 0.45)

                if rule_eval.rule_intent == "blocker":
                    confidence = min(0.95, 0.62 + 0.26 * relevance + 0.10 * trigger_boost)
                elif rule_eval.rule_intent == "open_question":
                    confidence = min(0.92, 0.56 + 0.28 * relevance + 0.10 * trigger_boost)
                elif rule_eval.rule_intent == "followup" and is_followup_target:
                    confidence = min(0.90, 0.72 + 0.16 * relevance + 0.10 * trigger_boost)
                else:
                    intent_conf = min(1.0, max(0.0, intent_res.score))
                    confidence = min(
                        0.92,
                        0.45 * relevance + 0.35 * intent_conf + 0.20 * need_score - 0.15 * interruption_cost + trigger_boost * 0.25,
                    )

            confidence = round(max(0.0, min(1.0, confidence)), 4)
            min_conf = float(agent.get("min_confidence", 0.65))
            if not is_explicit_for_agent and confidence < min_conf:
                rejected[aid] = f"below_min_confidence({confidence:.2f}<{min_conf:.2f})"
                continue

            if not is_explicit_for_agent and relevance < 0.35 and not trigger_hits:
                rejected[aid] = "low_domain_relevance"
                continue

            # Check per-agent cooldown & 10-min rate limit
            # Explicit mentions bypass the ordinary automatic response cooldown (cooldown_sec = 0.0),
            # while independent 10-minute rate limits and governance restrictions remain strictly enforced.
            max_10m = int(agent.get("max_msgs_per_10min", self.thresholds.default_max_msgs_per_10min))
            cooldown_sec = (
                0.0
                if is_explicit_for_agent
                else float(agent.get("cooldown_sec", self.thresholds.default_cooldown_sec))
            )
            allowed, limit_reason = self.cooldowns.can_speak(
                squad_id,
                aid,
                max_msgs_per_10min=max_10m,
                cooldown_sec=cooldown_sec,
                now=now,
            )
            if not allowed:
                rejected[aid] = limit_reason or "cooldown_active"
                continue

            mode = _resolve_speak_mode(
                explicit_mention=is_explicit_for_agent,
                default_mode=str(agent.get("default_mode", "suggest")),
                urgency=urgency,
            )
            wait_sec = (
                0.0
                if is_explicit_for_agent
                else float(
                    agent.get(
                        "wait_before_speaking_sec",
                        settings.get("wait_before_speaking_sec", self.thresholds.default_wait_before_speaking_sec),
                    )
                )
            )

            reason_parts = [f"intent={effective_intent}"]
            if is_explicit_for_agent:
                reason_parts.append("explicit_mention_or_reply")
            if rule_eval.rule_intent:
                reason_parts.append(f"rule={rule_eval.rule_intent}")
            if trigger_hits:
                reason_parts.append(f"triggers={','.join(trigger_hits[:3])}")
            reason_parts.append(f"domain={domain_raw:.3f}")

            candidates.append(
                {
                    "agent": aid,
                    "mode": mode,
                    "reason": "; ".join(reason_parts),
                    "confidence": confidence,
                    "urgency": urgency,
                    "wait_sec": wait_sec,
                    "intent": effective_intent,
                    "rule_hit": rule_eval.matched_rules[0] if rule_eval.matched_rules else None,
                    "_explicit": is_explicit_for_agent,
                    "_triggers": set(trigger_hits),
                    "_domain_raw": domain_raw,
                }
            )

        # 7. Multi-agent lead arbitration: pick one lead; others speak only if distinct & allowed
        candidates.sort(
            key=lambda c: (
                1 if c["_explicit"] else 0,
                c["confidence"],
                len(c["_triggers"]),
                c["_domain_raw"],
            ),
            reverse=True,
        )

        max_replies = int(settings.get("max_replies_per_turn", 1))
        chosen_ids: list[str] = []
        lead_triggers: set[str] = set()
        if candidates:
            lead = candidates[0]
            chosen_ids.append(lead["agent"])
            lead_triggers = set(lead["_triggers"])
            lead_score = lead["confidence"]

            for cand in candidates[1:]:
                if len(chosen_ids) >= max_replies and not cand["_explicit"]:
                    rejected[cand["agent"]] = "non_lead_capped_by_max_replies"
                    continue
                if cand["_explicit"]:
                    chosen_ids.append(cand["agent"])
                    continue
                # Non-lead implicit agent speaks only if it brings distinct triggers or strong independent domain score
                distinct_triggers = cand["_triggers"] - lead_triggers
                distinct_domain = cand["_domain_raw"] >= domain_floor and abs(lead_score - cand["confidence"]) <= 0.10
                if (distinct_triggers or distinct_domain) and len(chosen_ids) < max_replies:
                    chosen_ids.append(cand["agent"])
                else:
                    rejected[cand["agent"]] = "non_lead_redundant"

        if record_cooldown:
            for aid in chosen_ids:
                self.cooldowns.record_spoke(squad_id, aid, now=now)

        cand_by_id = {c["agent"]: c for c in candidates}
        decisions: list[dict[str, Any]] = []
        for agent in agents:
            if not agent.get("enabled", True):
                continue
            aid = agent["id"]
            if aid in chosen_ids:
                c = cand_by_id[aid]
                decisions.append(
                    {
                        "agent": aid,
                        "mode": c["mode"],
                        "reason": c["reason"],
                        "confidence": c["confidence"],
                        "urgency": c["urgency"],
                        "is_lead": aid == chosen_ids[0],
                        "wait_sec": c["wait_sec"],
                        "intent": c["intent"],
                        "rule_hit": c["rule_hit"],
                    }
                )
            else:
                decisions.append(
                    {
                        "agent": aid,
                        "mode": "none",
                        "reason": rejected.get(aid, "not_selected"),
                        "confidence": 0.0,
                        "urgency": "low",
                        "is_lead": False,
                        "wait_sec": 0.0,
                        "intent": effective_intent,
                        "rule_hit": rule_eval.matched_rules[0] if rule_eval.matched_rules else None,
                    }
                )

        output = {
            "squad_id": squad_id,
            "message_id": msg_id,
            "decisions": decisions,
            "replies": [],
            "silenced": len(chosen_ids) == 0,
            "latency_ms": round((time.perf_counter() - started) * 1000.0, 3),
        }
        if trace_id:
            output["trace_id"] = trace_id

        # Note: replies[] stays [] at policy stage until Step 5/6 generates text; validate schema
        # If silenced is False here (agents selected for reply generation), output still passes schema
        validate_decision_output(output)
        return output

    async def decide_with_wait(
        self,
        payload: dict[str, Any],
        *,
        fetch_newer_messages: Callable[[str, str], Awaitable[Sequence[Mapping[str, Any]]] | Sequence[Mapping[str, Any]]] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Run policy, wait wait_before_speaking_sec if required, and cancel if a human answers during wait."""
        initial = self.decide(payload, now=now, record_cooldown=False)
        if initial.get("silenced", True):
            return initial

        speaking = [d for d in initial["decisions"] if d["mode"] != "none"]
        max_wait = max((float(d.get("wait_sec", 0.0)) for d in speaking), default=0.0)

        if max_wait > 0.0 and fetch_newer_messages is not None:
            await sleep_fn(max_wait)
            maybe_msgs = fetch_newer_messages(payload["squad_id"], payload["message"]["id"])
            if hasattr(maybe_msgs, "__await__"):
                newer_msgs = await maybe_msgs  # type: ignore[misc]
            else:
                newer_msgs = maybe_msgs  # type: ignore[assignment]

            if did_human_answer_during_wait(payload["message"], newer_msgs):
                return self._build_silent_output(
                    squad_id=payload["squad_id"],
                    message_id=payload["message"]["id"],
                    agents=payload["agents"],
                    reason="Human answered during wait_before_speaking window; agent reply cancelled.",
                    intent=speaking[0].get("intent") or "open_question",
                    rule_hit="human_answered_during_wait",
                    started=time.perf_counter(),
                    trace_id=payload.get("trace_id"),
                )

        # Record cooldown now that decision survived the wait window
        for d in speaking:
            self.cooldowns.record_spoke(payload["squad_id"], d["agent"], now=now)
        return initial
