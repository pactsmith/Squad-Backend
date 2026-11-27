from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
import pytest

from app.services.chat_processing_service import _ensure_agent_workflow_on_path
_ensure_agent_workflow_on_path()

from app.schemas.chat_processing import ChatProcessingRequest
from app.services.chat_processing_service import build_default_chat_processing_service, ChatProcessingService
from llm.client import LLMClient, ProviderConfigError, LLMError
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
    assert auto_emb.is_fake is True


def test_embedder_auto_detects_onnx_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify get_embedder backend='auto' detects ONNX model file and selects OnnxEmbedder."""
    fake_onnx = tmp_path / "model.onnx"
    fake_onnx.write_bytes(b"mock onnx content")

    # Monkeypatch OnnxEmbedder.__init__ to avoid loading actual onnx runtime C-library on a dummy file
    init_called = []
    def mock_init(self: Any, model_dir: Path | str, **kwargs: Any) -> None:
        init_called.append(str(model_dir))
        self.model_dir = Path(model_dir)
        self.is_fake = False
        self.backend_name = "onnx"

    monkeypatch.setattr(OnnxEmbedder, "__init__", mock_init)

    emb = get_embedder(backend="auto", model_dir=tmp_path)
    assert isinstance(emb, OnnxEmbedder)
    assert len(init_called) == 1
    assert emb.is_fake is False


def test_all_six_supported_llm_providers_instantiation() -> None:
    """Verify all 6 supported provider types initialize without error in LLMClient."""
    supported_providers = [
        "fake",
        "ollama",
        "openai_compat",
        "openrouter",
        "deepseek",
        "gemini",
    ]
    for provider in supported_providers:
        client = LLMClient(provider=provider)
        assert provider in client.fallback_order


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


def test_missing_provider_credentials_fallback_to_fake(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify that when a remote provider lacks credentials, it automatically falls back to fake."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    client = LLMClient(provider="gemini", fallback_order=("gemini", "fake"))

    # Calling generate() should encounter missing GEMINI_API_KEY, fallback to fake, and succeed
    result = client.generate(
        system="You are tech-lead.",
        messages=[{"role": "user", "content": "Hello team"}],
    )
    assert result is not None
    assert len(result) > 0
    assert client.last_call_meta is not None
    assert client.last_call_meta.provider_used == "fake"
    assert "gemini" in client.last_call_meta.attempts
    assert "fake" in client.last_call_meta.attempts


def test_missing_llm_provider_credentials_without_fallback_fails_cleanly() -> None:
    """Verify that if all LLM providers fail, the service returns a clean pipeline_error without crashing."""
    class FailingLLMClient:
        fallback_order = ("gemini",)

        def generate(self, *args: Any, **kwargs: Any) -> str:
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
    assert result.processing_status == "failed"
    assert result.error_code == "pipeline_error"
    assert len(result.replies) == 0
