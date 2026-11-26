from __future__ import annotations

import json
import logging
from pathlib import Path

import httpx
import pytest

import worker
from contracts.validator import validate_decision_output
from llm.client import LLMClient, LLMError
from main import AgentServicePipeline
from orchestrator.embeddings import FakeEmbedder
from squad_loader import load_io

LocalScenarioSource = load_io("local_source").LocalScenarioSource
SupabaseWriter = load_io("supabase_writer").SupabaseWriter


def _write_fixture(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "scenarios": [
                    {
                        "id": "local-worker-test",
                        "turns": [
                            {
                                "squad_id": "sq-local",
                                "message": {
                                    "id": "fixture-message-1",
                                    "sender_id": "user-1",
                                    "sender_name": "Local Tester",
                                    "text": "@tech-lead please inspect the production 502 error",
                                    "is_agent": False,
                                },
                                "recent": [],
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return path


def test_local_fixture_reaches_pipeline_and_routes_to_existing_agent(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "fixture.json")
    active_worker = worker.build_local_worker(fixture)

    results = active_worker.run_once()

    assert len(results) == 1
    result = results[0]
    validate_decision_output(result)
    assert result["message_id"] == "fixture-message-1"
    assert result["silenced"] is False
    assert result["replies"][0]["agent"] == "tech-lead"
    assert active_worker.pipeline.embedder.is_fake is True
    assert active_worker.pipeline.llm_client.fallback_order == ("fake",)


def test_dry_run_worker_does_not_persist_reply(tmp_path: Path, caplog) -> None:
    caplog.set_level(logging.INFO, logger="squadchat.io.writer")
    requests: list[httpx.Request] = []

    def record_request(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json=[])

    writer = SupabaseWriter(
        dry_run=True,
        allow_write=False,
        supabase_url="https://local-test.invalid",
        service_key="not-used",
        http_transport=httpx.MockTransport(record_request),
    )
    pipeline = AgentServicePipeline(
        embedder=FakeEmbedder(),
        llm_client=LLMClient(provider="fake"),
        writer=writer,
    )
    source = LocalScenarioSource(_write_fixture(tmp_path / "fixture.json"))
    active_worker = worker.AgentServiceWorker(source, pipeline)

    results = active_worker.run_once()

    assert results[0]["replies"]
    assert writer.dry_run is True
    assert writer.allow_write is False
    assert any("DRY_RUN would_insert" in record.message for record in caplog.records)
    assert requests == []


def test_worker_is_disabled_without_explicit_opt_in(monkeypatch, capsys) -> None:
    def fail_if_started(*args, **kwargs):
        raise AssertionError("local worker must not be constructed without --run-local")

    monkeypatch.setattr(worker, "build_local_worker", fail_if_started)

    assert worker.main([]) == 0
    assert "Agent worker disabled" in capsys.readouterr().out


def test_local_worker_does_not_attempt_configured_llm_fallbacks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempted_providers: list[str] = []

    def fail_fake(self, system, messages, stream):
        raise LLMError("simulated fake-provider failure")

    def record_remote_attempt(self, system, messages, stream):
        attempted_providers.append("remote")
        raise AssertionError("local worker attempted a remote provider")

    monkeypatch.setenv("LLM_FALLBACK_ORDER", "openai_compat,ollama")
    monkeypatch.setattr(LLMClient, "_call_fake", fail_fake)
    monkeypatch.setattr(LLMClient, "_call_openai_compat", record_remote_attempt)
    monkeypatch.setattr(LLMClient, "_call_ollama", record_remote_attempt)

    active_worker = worker.build_local_worker(_write_fixture(tmp_path / "fixture.json"))
    assert active_worker.pipeline.llm_client.fallback_order == ("fake",)

    with pytest.raises(LLMError, match="All LLM providers failed"):
        active_worker.run_once()

    assert attempted_providers == []
