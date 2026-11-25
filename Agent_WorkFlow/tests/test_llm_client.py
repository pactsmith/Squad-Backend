"""Offline unit tests for Step 5 LLM adapter (no real network or paid API calls)."""

from __future__ import annotations

import logging

import httpx
import pytest

from llm.client import LLMClient, LLMError


def test_fake_provider_is_default_and_deterministic() -> None:
    client = LLMClient()
    out1 = client.generate(
        "mode=suggest; allow 'pass'",
        [{"role": "user", "content": "staging 502 de raha hai"}],
        stream=True,
    )
    out2 = client.generate(
        "mode=suggest; allow 'pass'",
        [{"role": "user", "content": "staging 502 de raha hai"}],
        stream=True,
    )
    assert out1 == out2
    assert client.last_call_meta is not None
    assert client.last_call_meta.provider_used == "fake"


def test_ollama_streaming_and_non_streaming_with_mock_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_MODEL", "test-local-model")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        payload = request.read().decode("utf-8")
        assert '"test-local-model"' in payload
        if '"stream": true' in payload or '"stream":true' in payload:
            ndjson = (
                '{"message":{"content":"Staging "},"done":false}\n'
                '{"message":{"content":"502 fixed."},"done":true}\n'
            )
            return httpx.Response(200, content=ndjson.encode("utf-8"))
        return httpx.Response(200, json={"message": {"content": "Non-stream reply"}})

    transport = httpx.MockTransport(handler)
    client = LLMClient(provider="ollama", fallback_order=["fake"], http_transport=transport)

    assert client.generate("sys", [{"role": "user", "content": "hi"}], stream=True) == "Staging 502 fixed."
    assert client.last_call_meta is not None
    assert client.last_call_meta.provider_used == "ollama"
    assert client.last_call_meta.model == "test-local-model"
    assert client.generate("sys", [{"role": "user", "content": "hi"}], stream=False) == "Non-stream reply"


def test_openai_compat_sse_streaming_and_missing_model_env_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    # Missing OPENAI_COMPAT_MODEL must fail config validation and fall back to fake
    monkeypatch.delenv("OPENAI_COMPAT_MODEL", raising=False)
    monkeypatch.setenv("OPENAI_COMPAT_API_KEY", "test-key-123")
    monkeypatch.setenv("OPENAI_COMPAT_BASE_URL", "https://api.example.com/v1")

    client_fallback = LLMClient(provider="openai_compat", fallback_order=["fake"])
    res_fb = client_fallback.generate("sys", [{"role": "user", "content": "hello"}], stream=True)
    assert res_fb
    assert client_fallback.last_call_meta is not None
    assert client_fallback.last_call_meta.provider_used == "fake"
    assert client_fallback.last_call_meta.attempts == ("openai_compat", "fake")

    # With env vars set, SSE stream is parsed cleanly
    monkeypatch.setenv("OPENAI_COMPAT_MODEL", "compat-test-model")

    def sse_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer test-key-123"
        sse = (
            'data: {"choices":[{"delta":{"content":"Check "}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"PR diff"}}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, content=sse.encode("utf-8"))

    client_ok = LLMClient(
        provider="openai_compat",
        fallback_order=["fake"],
        http_transport=httpx.MockTransport(sse_handler),
    )
    assert client_ok.generate("sys", [{"role": "user", "content": "bug"}], stream=True) == "Check PR diff"
    assert client_ok.last_call_meta is not None
    assert client_ok.last_call_meta.provider_used == "openai_compat"


def test_timeout_triggers_fallback_or_error_when_no_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_MODEL", "slow-model")

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("simulated timeout", request=request)

    transport = httpx.MockTransport(timeout_handler)
    client_fb = LLMClient(provider="ollama", fallback_order=["fake"], timeout_sec=0.2, http_transport=transport)
    reply = client_fb.generate("sys", [{"role": "user", "content": "status?"}], stream=False)
    assert reply
    assert client_fb.last_call_meta is not None
    assert client_fb.last_call_meta.attempts == ("ollama", "fake")

    # Without fake fallback, raises LLMError cleanly
    client_strict = LLMClient(provider="ollama", fallback_order=[], timeout_sec=0.2, http_transport=transport)
    with pytest.raises(LLMError):
        client_strict.generate("sys", [{"role": "user", "content": "status?"}], stream=False)


def test_info_logs_never_contain_prompt_or_chat_history(caplog: pytest.LogCaptureFixture) -> None:
    secret_prompt = "CONFIDENTIAL_SYSTEM_PROMPT_MARKER_991"
    secret_chat = "PRIVATE_USER_CHAT_HISTORY_TOKEN_772"
    client = LLMClient(provider="fake")

    with caplog.at_level(logging.INFO, logger="squadchat.llm"):
        client.generate(secret_prompt, [{"role": "user", "content": secret_chat}], stream=True)

    joined_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "llm.generate status=ok" in joined_logs
    assert secret_prompt not in joined_logs
    assert secret_chat not in joined_logs
