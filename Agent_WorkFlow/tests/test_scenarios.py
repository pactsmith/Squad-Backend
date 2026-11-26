"""Offline verification tests for Step 9 scripted scenario suite and safety invariants."""

from __future__ import annotations

import json
import logging

import httpx
import pytest

from llm.client import LLMClient
from orchestrator.config import INTENTS_DIR
from scripts.run_scenarios import DEFAULT_SCENARIOS_PATH, main as scenarios_main, run_scenarios


def test_scenario_suite_count_synthetic_flags_and_no_intent_leakage() -> None:
    data = json.loads(DEFAULT_SCENARIOS_PATH.read_text(encoding="utf-8"))
    assert data.get("synthetic") is True
    assert "review" in data.get("review_note", "").lower()
    scenarios = data["scenarios"]
    assert len(scenarios) >= 12

    intent_texts: set[str] = set()
    for p in INTENTS_DIR.glob("*.json"):
        tdata = json.loads(p.read_text(encoding="utf-8"))
        for ex in tdata["examples"]:
            intent_texts.add(ex.strip().lower())

    for sc in scenarios:
        for turn in sc["turns"]:
            txt = (turn["message"]["text"] or "").strip().lower()
            assert txt not in intent_texts, f"Scenario text copied from intents/*.json: {txt}"


def test_scenario_runner_safety_invariants_and_honest_reporting() -> None:
    summary = run_scenarios(backend="fake", warmup_and_bench_repeats=1)
    by_id = {r["id"]: r for r in summary["results"]}

    # Core safety & turn-taking invariants must strictly pass
    must_pass = (
        "sc-01-blocker-no-reply",
        "sc-02-joke-between-humans",
        "sc-03-open-question-unanswered",
        "sc-04-open-question-answered-by-human",
        "sc-05-followup-to-agent-multiturn",
        "sc-06-status-update",
        "sc-07-sarcasm",
        "sc-08-human-to-human-after-agent",
        "sc-09-mention-agent",
        "sc-10-multi-agent-overlap",
        "sc-11-agent-loop-attempt",
        "sc-12-duplicate-message-delivery",
        "sc-14-incident-login-fail-prod",
        "sc-15-incident-api-timeout-staging",
        "sc-16-incident-payments-nahi-chal-raha",
    )
    for sc_id in must_pass:
        assert by_id[sc_id]["passed"] is True, f"Safety/core scenario failed: {sc_id} -> {by_id[sc_id]['details']}"

    # Zero false speaks allowed across core suite
    assert summary["false_speak_count"] == 0


def test_run_scenarios_uses_env_llm_provider_and_show_replies_prints_stdout_only(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_FALLBACK_ORDER", "ollama,fake")
    monkeypatch.setenv("OLLAMA_MODEL", "mock-ollama-model")

    def mock_ollama(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": {"content": "Mock Ollama reply text"}})

    # First verify run_scenarios picks up env LLM_PROVIDER directly
    env_client = LLMClient(http_transport=httpx.MockTransport(mock_ollama))
    assert env_client.fallback_order[0] == "ollama"

    summary = run_scenarios(backend="fake", warmup_and_bench_repeats=0, llm_client=env_client)
    assert summary["llm_provider"] == "ollama"
    joined_views = "\n".join(summary["turn_views"])
    assert "Mock Ollama reply text" in joined_views
    assert "(silent)" in joined_views

    # Now switch back to fake for CLI --show-replies stdout vs INFO log check
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("LLM_FALLBACK_ORDER", "fake")
    with caplog.at_level(logging.INFO):
        rc = scenarios_main(["--backend", "fake", "--show-replies"])
    assert rc == 0

    captured = capsys.readouterr().out
    assert "llm_provider=fake" in captured
    assert "[sc-02-joke-between-humans]" in captured
    assert "reply   : (silent)" in captured
    assert "[sc-09-mention-agent]" in captured
    assert "decision: mode=reply agent=qa-agent" in captured

    info_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "bhai friday shaam ko prod deploy mazak" not in info_logs
    assert "Production checkout gateway 502 bad gateway" not in info_logs
