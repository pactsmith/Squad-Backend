"""Unit and regression tests for semantic routing accuracy and classifier evaluation.

Verifies:
1. Reported issue: Question with score=0.8464 and gap=0.0011 is suppressed under baseline (0.87/0.015)
   and successfully routed under calibrated thresholds (0.83/0.0010).
2. Actionable intent competition: Tiny gap between two actionable intents (open_question vs followup)
   does not falsely silence the inquiry.
3. Blocker detection: Production and staging blockers remain 100% reliably routed.
4. Human-to-human suppression: Hinglish pronouns and peer addressing remain strictly silenced.
5. Explicit mentions: @agent handles bypass implicit thresholds; unsupported handles are not routed.
6. Configurable environment variables: Threshold overrides are honored dynamically.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
import pytest

from app.services.chat_processing_service import _ensure_agent_workflow_on_path
_ensure_agent_workflow_on_path()

from app.config import settings
from orchestrator.config import OrchestratorThresholds, get_thresholds
from orchestrator.embeddings import FakeEmbedder, IntentMatchResult, match_intent
from orchestrator.policy import PolicyEngine


def _agents() -> list[dict[str, Any]]:
    return [
        {
            "id": "tech-lead",
            "name": "Tech Lead",
            "role": "Architecture, PR reviews & production blockers",
            "enabled": True,
            "default_mode": "reply",
            "triggers": ["502", "500", "architecture", "database", "postgres", "latency", "deploy", "prod", "pooling"],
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


def _payload(text: str, *, msg_id: str = "m1", mentions: list[str] | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "id": msg_id,
        "sender_id": "u-eng",
        "sender_name": "Rohan",
        "text": text,
        "is_agent": False,
        "depth": 0,
        "created_at": "2026-11-27T10:00:00Z",
    }
    if mentions:
        msg["mentions"] = mentions
    return {
        "squad_id": "squad-dev",
        "message": msg,
        "recent": [],
        "agents": _agents(),
        "settings": {
            "silence_by_default": True,
            "max_agent_depth": 1,
            "wait_before_speaking_sec": 6.0,
            "max_replies_per_turn": 1,
        },
    }


def test_reported_question_score_and_gap_resolution() -> None:
    """
    Verify the forensic investigation case:
    A normal question received intent_score = 0.8464, intent_gap = 0.0011.
    - Under baseline (min_score=0.87, min_gap=0.015): it is silenced (both low_score and small_gap).
    - Under tuned (min_score=0.83, min_gap=0.0010): it passes and is NOT silenced.
    """
    # 1. Baseline thresholds
    baseline_cfg = OrchestratorThresholds(
        intent_min_score=0.87,
        intent_min_gap=0.015,
        domain_min_score=0.86,
    )
    # 2. Tuned thresholds
    tuned_cfg = OrchestratorThresholds(
        intent_min_score=0.83,
        intent_min_gap=0.0010,
        domain_min_score=0.82,
    )

    class MockEmbedder:
        backend_name = "onnx_int8"
        is_fake = False

        def embed(self, texts: list[str]) -> Any:
            import numpy as np
            return np.ones((len(texts), 384), dtype=np.float32)

    # Simulate classifier scoring matching the forensic investigation report
    def mock_score_labels(self, query_text: str, **kwargs: Any) -> dict[str, float]:
        return {
            "open_question": 0.8464,
            "followup": 0.8453,
            "no_action": 0.7200,
            "status_update": 0.7100,
            "blocker": 0.7000,
        }

    from orchestrator.embeddings import CachedMatcher
    orig_score = CachedMatcher.score_labels
    CachedMatcher.score_labels = mock_score_labels  # type: ignore
    try:
        # Evaluation under baseline
        res_baseline = match_intent(
            "How do I configure postgres connection pooling with supabase?",
            embedder=MockEmbedder(),  # type: ignore
            thresholds=baseline_cfg,
        )
        assert res_baseline.silenced is True
        assert res_baseline.top_intent is None
        assert "low_score(0.846<0.870)" in (res_baseline.silence_reason or "")

        # Evaluation under tuned
        res_tuned = match_intent(
            "How do I configure postgres connection pooling with supabase?",
            embedder=MockEmbedder(),  # type: ignore
            thresholds=tuned_cfg,
        )
        assert res_tuned.silenced is False
        assert res_tuned.top_intent == "open_question"
        assert res_tuned.score == 0.8464
        assert res_tuned.gap == 0.0011
        assert res_tuned.silence_reason is None
    finally:
        CachedMatcher.score_labels = orig_score


def test_actionable_intent_competition_does_not_silence() -> None:
    """
    Verify that when top-1 and top-2 are both actionable intents (open_question vs followup),
    a tiny gap does not trigger silence when the silent alternative is far below.
    """
    cfg = OrchestratorThresholds(
        intent_min_score=0.83,
        intent_min_gap=0.0010,
    )

    class MockEmbedder:
        backend_name = "onnx_int8"
        is_fake = False
        def embed(self, texts: list[str]) -> Any:
            import numpy as np
            return np.ones((len(texts), 384), dtype=np.float32)

    # 1. Both actionable, gap is tiny (0.0005 < 0.0010), but silent intent is far (0.7000)
    def mock_scores_actionable(self, query_text: str, **kwargs: Any) -> dict[str, float]:
        return {
            "open_question": 0.8500,
            "followup": 0.8495,  # gap = 0.0005
            "no_action": 0.7000,  # silent gap = 0.1500 >> 0.0010
            "status_update": 0.6900,
            "blocker": 0.7100,
        }

    # 2. Actionable vs silent: open_question vs no_action has tiny gap (0.0005 < 0.0010)
    def mock_scores_competing_silent(self, query_text: str, **kwargs: Any) -> dict[str, float]:
        return {
            "open_question": 0.8500,
            "no_action": 0.8495,  # gap = 0.0005 to silent intent!
            "followup": 0.7000,
            "status_update": 0.6900,
            "blocker": 0.7100,
        }

    from orchestrator.embeddings import CachedMatcher
    orig_score = CachedMatcher.score_labels
    try:
        CachedMatcher.score_labels = mock_scores_actionable  # type: ignore
        res1 = match_intent("Should we use Redis or Postgres for queues?", embedder=MockEmbedder(), thresholds=cfg)  # type: ignore
        # Both are actionable; should NOT be silenced because inquiry is clearly actionable
        assert res1.silenced is False
        assert res1.top_intent == "open_question"

        CachedMatcher.score_labels = mock_scores_competing_silent  # type: ignore
        res2 = match_intent("Should we use Redis or Postgres for queues?", embedder=MockEmbedder(), thresholds=cfg)  # type: ignore
        # Actionable vs silent ambiguity: MUST be silenced for caution
        assert res2.silenced is True
        assert res2.top_intent is None
        assert "small_gap" in (res2.silence_reason or "")
    finally:
        CachedMatcher.score_labels = orig_score


def test_blocker_detection_remains_reliable() -> None:
    """Verify that critical technical blockers are reliably detected and routed to agents."""
    engine = PolicyEngine(embedder=FakeEmbedder())

    blockers = [
        "live checkout webhook HMAC signature reject kar raha hai orders stuck hain",
        "kubernetes pod OOMKilled ho raha hai Har 2 minute mein restart loop mein hai",
        "nginx upstream timed out aa raha hai kisi bhi dashboard API pe response nahi mil raha",
        "Supabase auth refresh endpoint 500 de raha hai sab users logout ho gaye",
        "critical regression in billing worker causing duplicate invoice charges",
        "production database connection pool exhausted returning 503 service unavailable",
    ]

    for i, b in enumerate(blockers):
        engine = PolicyEngine(embedder=FakeEmbedder())
        out = engine.decide(_payload(b, msg_id=f"msg-blk-{i}"))
        assert out["silenced"] is False, f"Blocker incorrectly silenced: {b}"
        assert len(out["replies"]) > 0 or any(d["mode"] in ("reply", "suggest", "interrupt") for d in out["decisions"]), f"No agent reply for blocker: {b}"


def test_human_to_human_messages_remain_silenced() -> None:
    """Verify that human-to-human messages (Hinglish pronouns, peer addressing) are strictly silenced."""
    engine = PolicyEngine(embedder=FakeEmbedder())

    h2h_messages = [
        "Aarav tu kal office aayega kya?",
        "Rohan tumne PR review kar liya kya?",
        "Priya aapne staging deployment verify kiya?",
        "Vikram tera laptop charge ho gaya?",
        "tum dono milkar migration test kar lo please",
        "Neha tujhe client ka mail mila kya?",
        "Suresh aapka coffee mug kitchen mein reh gaya",
        "tere branch pe rebase conflict solve hua kya?",
        "Ananya tu commit push kar de main pull kar lunga",
    ]

    for h2h in h2h_messages:
        out = engine.decide(_payload(h2h, msg_id=f"msg-h2h-{hash(h2h)}"))
        assert out["silenced"] is True, f"H2H message incorrectly routed to agent: {h2h}"
        assert len(out["replies"]) == 0
        assert all(d["mode"] == "none" for d in out["decisions"])


def test_explicit_agent_mentions_bypass_implicit_thresholds() -> None:
    """Verify that explicit @agent mentions bypass implicit embedding thresholds while unknown handles stay quiet."""
    engine = PolicyEngine(embedder=FakeEmbedder())

    # Supported executable agent mentions
    out1 = engine.decide(_payload("@tech-lead please review the schema migration", msg_id="m-exp-1", mentions=["tech-lead"]))
    assert out1["silenced"] is False
    assert any(d["agent"] == "tech-lead" and d["mode"] in ("reply", "suggest") for d in out1["decisions"])

    out2 = engine.decide(_payload("@qa-agent run smoke tests on direct messaging", msg_id="m-exp-2", mentions=["qa-agent"]))
    assert out2["silenced"] is False
    assert any(d["agent"] == "qa-agent" and d["mode"] in ("reply", "suggest") for d in out2["decisions"])

    # General AI alias (@ai routes canonically to tech-lead)
    out3 = engine.decide(_payload("@ai what is the best strategy for caching Redis session tokens?", msg_id="m-exp-3", mentions=["ai"]))
    assert out3["silenced"] is False
    assert any(d["agent"] == "tech-lead" and d["mode"] in ("reply", "suggest") for d in out3["decisions"])

    # Unsupported template agent mention (@ux-designer has no backend runner)
    out4 = engine.decide(_payload("@ux-designer do we have dark mode tokens?", msg_id="m-exp-4", mentions=["ux-designer"]))
    assert out4["silenced"] is True
    assert len(out4["replies"]) == 0

    # Unrecognized arbitrary handle (@randomhandle99)
    out5 = engine.decide(_payload("@randomhandle99 check this bug", msg_id="m-exp-5", mentions=["randomhandle99"]))
    assert out5["silenced"] is True
    assert len(out5["replies"]) == 0


def test_threshold_environment_variables_are_respected(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify that threshold values can be tuned via environment variables in app/config.py and orchestrator/config.py."""
    monkeypatch.setenv("INTENT_MIN_SCORE", "0.81")
    monkeypatch.setenv("INTENT_MIN_GAP", "0.0025")
    monkeypatch.setenv("DOMAIN_MIN_SCORE", "0.79")
    monkeypatch.setenv("FAKE_INTENT_MIN_SCORE", "0.27")
    monkeypatch.setenv("FAKE_INTENT_MIN_GAP", "0.012")
    monkeypatch.setenv("FAKE_DOMAIN_MIN_SCORE", "0.19")

    # App Settings reflection
    assert settings.INTENT_MIN_SCORE == 0.81
    assert settings.INTENT_MIN_GAP == 0.0025
    assert settings.DOMAIN_MIN_SCORE == 0.79
    assert settings.FAKE_INTENT_MIN_SCORE == 0.27
    assert settings.FAKE_INTENT_MIN_GAP == 0.012
    assert settings.FAKE_DOMAIN_MIN_SCORE == 0.19

    # Orchestrator Thresholds reflection
    thresh = get_thresholds()
    assert thresh.intent_min_score == 0.81
    assert thresh.intent_min_gap == 0.0025
    assert thresh.domain_min_score == 0.79
    assert thresh.fake_intent_min_score == 0.27
    assert thresh.fake_intent_min_gap == 0.012
    assert thresh.fake_domain_min_score == 0.19
