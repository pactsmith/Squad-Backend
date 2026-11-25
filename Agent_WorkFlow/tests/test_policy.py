"""Unit tests for Step 4 policy, cooldowns, rate limiting, dedupe, lock guard, and wait cancellation."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from orchestrator.cooldown import (
    BoundedDedupeCache,
    CooldownTracker,
    InstanceAlreadyRunningError,
    SingleInstanceLock,
)
from orchestrator.embeddings import FakeEmbedder
from orchestrator.policy import PolicyEngine, did_human_answer_during_wait


def _agents() -> list[dict]:
    return [
        {
            "id": "tech-lead",
            "name": "Tech Lead",
            "role": "Architecture, PR reviews & production blockers",
            "enabled": True,
            "default_mode": "reply",
            "triggers": ["502", "500", "architecture", "database", "latency", "deploy", "prod"],
            "max_msgs_per_10min": 3,
            "cooldown_sec": 30.0,
            "min_confidence": 0.65,
            "wait_before_speaking_sec": 6.0,
            "verbosity": "concise",
        },
        {
            "id": "qa-agent",
            "name": "QA Agent",
            "role": "Testing, verification & edge cases",
            "enabled": True,
            "default_mode": "suggest",
            "triggers": ["regression", "flaky", "repro", "qa", "test", "staging"],
            "max_msgs_per_10min": 3,
            "cooldown_sec": 30.0,
            "min_confidence": 0.65,
            "wait_before_speaking_sec": 6.0,
            "verbosity": "concise",
        },
        {
            "id": "product-mgr",
            "name": "Product Manager",
            "role": "Product scope, user stories & metrics",
            "enabled": True,
            "default_mode": "suggest",
            "triggers": ["scope", "sprint", "kpi", "acceptance", "roadmap"],
            "max_msgs_per_10min": 3,
            "cooldown_sec": 30.0,
            "min_confidence": 0.65,
            "wait_before_speaking_sec": 6.0,
            "verbosity": "concise",
        },
    ]


def _payload(
    text: str,
    *,
    msg_id: str = "m1",
    is_agent: bool = False,
    depth: int = 0,
    max_replies: int = 1,
    recent: list[dict] | None = None,
    agents: list[dict] | None = None,
) -> dict:
    return {
        "squad_id": "squad-1",
        "message": {
            "id": msg_id,
            "sender_id": "tech-lead" if is_agent else "u1",
            "sender_name": "Tech Lead" if is_agent else "Aarav",
            "text": text,
            "is_agent": is_agent,
            "depth": depth,
            "created_at": "2026-11-26T00:00:00Z",
        },
        "recent": recent or [],
        "agents": agents if agents is not None else _agents(),
        "settings": {
            "silence_by_default": True,
            "max_agent_depth": 1,
            "wait_before_speaking_sec": 6.0,
            "max_replies_per_turn": max_replies,
        },
    }


def _engine() -> PolicyEngine:
    return PolicyEngine(embedder=FakeEmbedder())


def test_single_instance_lock_prevents_second_instance(tmp_path: Path) -> None:
    lock_file = tmp_path / "svc.lock"
    lock1 = SingleInstanceLock(lock_file)
    lock2 = SingleInstanceLock(lock_file)
    lock1.acquire()
    try:
        with pytest.raises(InstanceAlreadyRunningError):
            lock2.acquire()
    finally:
        lock1.release()
    # After release, re-acquire succeeds
    with SingleInstanceLock(lock_file):
        assert lock_file.is_file()
    assert not lock_file.exists()


def test_dedupe_prevents_duplicate_message_processing() -> None:
    eng = _engine()
    p = _payload("@tech-lead staging 502 error aa raha hai", msg_id="msg-dup-1")
    first = eng.decide(p, now=100.0)
    assert first["silenced"] is False
    assert any(d["mode"] == "reply" and d["agent"] == "tech-lead" for d in first["decisions"])

    second = eng.decide(p, now=101.0)
    assert second["silenced"] is True
    assert second["decisions"][0]["rule_hit"] == "duplicate_message_id"


def test_agent_loop_guard_blocks_agent_messages() -> None:
    eng = _engine()
    out = eng.decide(
        _payload("@qa-agent check staging 502 error", msg_id="m-loop", is_agent=True, depth=1),
        now=100.0,
    )
    assert out["silenced"] is True
    assert all(d["mode"] == "none" for d in out["decisions"])
    assert out["decisions"][0]["rule_hit"] == "agent_sender"


def test_mentioned_gets_reply_and_implicit_gets_suggest_or_react_only() -> None:
    eng = _engine()
    explicit = eng.decide(_payload("@tech-lead prod database error aa raha hai", msg_id="m-exp"), now=10.0)
    tl_exp = next(d for d in explicit["decisions"] if d["agent"] == "tech-lead")
    assert tl_exp["mode"] == "reply"
    assert tl_exp["wait_sec"] == 0.0

    # Implicit blocker for tech-lead (even though profile default_mode is "reply") -> capped to "suggest"!
    implicit = eng.decide(
        _payload("prod database 502 error aa raha hai deploy stuck hai", msg_id="m-imp"),
        now=100.0,
    )
    tl_imp = next(d for d in implicit["decisions"] if d["agent"] == "tech-lead")
    assert tl_imp["mode"] == "suggest"
    assert tl_imp["wait_sec"] == 6.0


def test_cooldown_and_10min_rate_limit_hold_on_flood() -> None:
    eng = _engine()
    # First speaks at t=0
    out1 = eng.decide(_payload("prod 502 error aa raha hai", msg_id="m1"), now=0.0)
    assert any(d["agent"] == "tech-lead" and d["mode"] == "suggest" for d in out1["decisions"])

    # Flood within 30s cooldown at t=5 -> tech-lead blocked by cooldown (qa-agent/pm shouldn't steal if low conf or cooldown holds for tech-lead)
    out2 = eng.decide(_payload("prod 502 error aa raha hai", msg_id="m2"), now=5.0)
    tl2 = next(d for d in out2["decisions"] if d["agent"] == "tech-lead")
    assert tl2["mode"] == "none"
    assert "cooldown" in tl2["reason"]

    # Speak at t=35 and t=70 -> hits max_msgs_per_10min=3
    assert eng.decide(_payload("@tech-lead check prod 500 error", msg_id="m3"), now=35.0)["silenced"] is False
    assert eng.decide(_payload("@tech-lead check prod 500 error", msg_id="m4"), now=70.0)["silenced"] is False

    # 4th attempt within 10 minutes at t=110 -> blocked by 10-min rate limit!
    out5 = eng.decide(_payload("@tech-lead check prod 500 error", msg_id="m5"), now=110.0)
    assert out5["silenced"] is True
    tl5 = next(d for d in out5["decisions"] if d["agent"] == "tech-lead")
    assert "rate_limit_10min" in tl5["reason"]


def test_multi_agent_picks_one_lead_and_distinct_secondary_only_when_allowed() -> None:
    eng = _engine()
    # With max_replies_per_turn=1, only 1 lead speaks even when both tech-lead & qa triggers fire
    out_single = eng.decide(
        _payload("staging deploy 502 regression fail ho raha hai test crash", msg_id="m-multi-1", max_replies=1),
        now=10.0,
    )
    speaking_single = [d for d in out_single["decisions"] if d["mode"] != "none"]
    assert len(speaking_single) == 1
    assert speaking_single[0]["is_lead"] is True

    # With max_replies_per_turn=2, secondary speaks ONLY if distinct triggers match
    eng2 = _engine()
    out_dual = eng2.decide(
        _payload("prod database 502 error plus staging regression test fail", msg_id="m-multi-2", max_replies=2),
        now=10.0,
    )
    speaking_dual = [d for d in out_dual["decisions"] if d["mode"] != "none"]
    assert len(speaking_dual) == 2
    assert sum(1 for d in speaking_dual if d["is_lead"]) == 1


def test_wait_before_speaking_cancels_when_human_answers() -> None:
    eng = _engine()
    p = _payload("kya hum retry limit 3 rakhein ya 5 rakhein?", msg_id="m-oq-1")

    async def fake_sleep(_: float) -> None:
        return None

    def human_answered_fetch(_sq: str, _mid: str) -> list[dict]:
        return [
            {
                "id": "m-oq-2",
                "sender_id": "u2",
                "sender_name": "Priya",
                "text": "3 retries rakhte hain exponential backoff ke saath",
                "is_agent": False,
                "reply_to": {"id": "m-oq-1"},
                "created_at": "2026-11-26T00:00:04Z",
            }
        ]

    res_cancelled = asyncio.run(
        eng.decide_with_wait(p, fetch_newer_messages=human_answered_fetch, sleep_fn=fake_sleep, now=10.0)
    )
    assert res_cancelled["silenced"] is True
    assert res_cancelled["decisions"][0]["rule_hit"] == "human_answered_during_wait"

    # When only an emoji or nothing arrives, agent proceeds
    eng2 = _engine()
    res_proceeds = asyncio.run(
        eng2.decide_with_wait(
            p,
            fetch_newer_messages=lambda _sq, _mid: [
                {"id": "m-emoji", "sender_id": "u2", "text": "👀", "is_agent": False, "created_at": "2026-11-26T00:00:04Z"}
            ],
            sleep_fn=fake_sleep,
            now=10.0,
        )
    )
    assert res_proceeds["silenced"] is False


def test_bounded_dedupe_and_cooldown_do_not_grow_unbounded() -> None:
    cache = BoundedDedupeCache(max_entries=5, ttl_sec=60.0)
    for i in range(20):
        cache.mark_seen("sq", f"m-{i}", now=float(i))
    assert len(cache) == 5

    tracker = CooldownTracker(max_keys=4)
    for i in range(10):
        tracker.record_spoke("sq", f"agent-{i}", now=float(i))
    assert len(tracker._history) == 4


def test_policy_routes_state_followup_to_recent_agent_and_silences_human_reply() -> None:
    eng = _engine()
    recent = [
        {
            "id": "m0",
            "sender_id": "qa-agent",
            "agent_id": "qa-agent",
            "sender_name": "QA Agent",
            "text": "Staging regression logs share karo.",
            "is_agent": True,
            "created_at": "2026-11-25T23:59:00Z",
        },
        {
            "id": "m1",
            "sender_id": "u2",
            "sender_name": "Priya",
            "text": "main abhi dekhti hu",
            "is_agent": False,
            "created_at": "2026-11-25T23:59:30Z",
        },
    ]
    out_fu = eng.decide(
        _payload("kaunse module ke logs chahiye?", msg_id="m-fu-state", recent=recent),
        now=10.0,
    )
    assert out_fu["silenced"] is False
    qa_dec = next(d for d in out_fu["decisions"] if d["agent"] == "qa-agent")
    assert qa_dec["mode"] == "suggest"
    assert qa_dec["intent"] == "followup"

    # Human replying to Priya (m1) right after QA Agent spoke stays silent
    p_human_reply = _payload("haan tum bhej do", msg_id="m-h-reply", recent=recent)
    p_human_reply["message"]["reply_to"] = {"id": "m1"}
    out_h = eng.decide(p_human_reply, now=20.0)
    assert out_h["silenced"] is True
    assert out_h["decisions"][0]["rule_hit"] == "reply_to_human"
