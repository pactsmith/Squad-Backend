from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
import pytest

from app.services.chat_processing_service import _ensure_agent_workflow_on_path
_ensure_agent_workflow_on_path()

from app.schemas.chat_processing import ChatProcessingRequest
from app.services.chat_processing_service import build_default_chat_processing_service
from llm.client import LLMClient
from orchestrator.embeddings import FakeEmbedder, OnnxEmbedder, get_embedder
from squad_loader import load_logging

ShadowLogger = load_logging("shadow_log").ShadowLogger


def test_embedder_auto_and_explicit_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify get_embedder backend='auto' falls back to FakeEmbedder when no ONNX model is found, and respects fake."""
    monkeypatch.setenv("EMBEDDER_BACKEND", "fake")
    fake_emb = get_embedder(backend="fake")
    assert isinstance(fake_emb, FakeEmbedder)
    assert fake_emb.is_fake is True

    # 'auto' with empty directory falls back cleanly to FakeEmbedder
    auto_emb = get_embedder(backend="auto", model_dir=tmp_path)
    assert isinstance(auto_emb, FakeEmbedder)


def test_llm_provider_and_fallback_configuration_respected(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify build_default_chat_processing_service respects LLM_PROVIDER and LLM_FALLBACK_ORDER."""
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_FALLBACK_ORDER", "deepseek,fake")

    service = build_default_chat_processing_service(
        squads_repository=object(),
        messages_repository=object(),
    )
    client = service.pipeline.llm_client
    assert client.fallback_order == ("ollama", "deepseek", "fake")


def test_shadow_logger_initialized_and_hashes_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify ShadowLogger is initialized and records decision logs with hashed text without logging raw messages."""
    log_file = tmp_path / "test_decisions.jsonl"
    monkeypatch.setenv("SHADOW_LOG_PATH", str(log_file))
    monkeypatch.setenv("SHADOW_LOG_INCLUDE_TEXT", "false")
    monkeypatch.setenv("LLM_PROVIDER", "fake")

    service = build_default_chat_processing_service(
        squads_repository=object(),
        messages_repository=object(),
    )
    assert isinstance(service.pipeline.shadow_logger, ShadowLogger)

    # Log a decision
    logger = service.pipeline.shadow_logger
    record = logger.log_decision(
        message_id="msg-123",
        squad_id="squad-1",
        message_text="Secret user query with sensitive content",
        intent="open_question",
        scores={"confidence": 0.95},
        chosen_mode="suggest",
        agent="tech-lead",
        reason="domain_match",
        latency_ms=12.5,
    )

    assert "text_hash" in record
    assert "Secret user query" not in record.get("text", "")
    assert record["agent"] == "tech-lead"
    assert record["chosen_mode"] == "suggest"

    # Verify file was written
    assert log_file.exists()
    lines = log_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    data = json.loads(lines[0])
    assert data["message_id"] == "msg-123"
    assert "text_hash" in data
    assert "Secret user query" not in lines[0]


def test_missing_llm_provider_credentials_handled_gracefully() -> None:
    """Verify that if an agent LLM fails (e.g. missing API key / network failure), the pipeline silences rather than crashing."""
    class FailingLLMClient:
        fallback_order = ("gemini",)

        def generate(self, *args: Any, **kwargs: Any) -> str:
            from llm.client import ProviderConfigError
            raise ProviderConfigError("GEMINI_API_KEY environment variable must be set to a valid key")

    class SimpleGroupRepo:
        def get_by_id(self, squad_id: str) -> dict[str, Any]:
            return {
                "id": squad_id,
                "permanent_agent_ids": ["tech-lead"],
            }

    class SimpleContextRepo:
        def fetch_messages(self, squad_id: str, limit: int = 10) -> list[dict[str, Any]]:
            return []

    service = build_default_chat_processing_service(
        squads_repository=SimpleGroupRepo(),
        messages_repository=SimpleContextRepo(),
        llm_client=FailingLLMClient(),  # type: ignore[arg-type]
    )

    req = ChatProcessingRequest(
        squad_id="accident-detection",
        message_id="msg-failover-1",
        sender_id="user-1",
        sender_name="Test User",
        role_title="Member",
        text="What is the status of the pipeline @tech-lead?",
    )

    result = service.process(req)
    assert result is not None
    assert result.message_id == "msg-failover-1"
    # Even though LLM failed, turn completed gracefully without crashing
    assert result.processing_status == "failed"
    assert result.error_code == "pipeline_error"
    assert len(result.replies) == 0
