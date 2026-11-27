"""Offline unit tests for Step 5 LLM adapter (no real network or paid API calls)."""

from __future__ import annotations

import json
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


def test_openrouter_adapter_streaming_and_non_streaming(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-secret-key-999")
    monkeypatch.setenv("OPENROUTER_MODEL", "openai/gpt-4o-mini")

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer or-secret-key-999"
        body = json.loads(request.read().decode("utf-8"))
        assert body["model"] == "openai/gpt-4o-mini"
        if body["stream"]:
            sse = 'data: {"choices":[{"delta":{"content":"OR "}}]}\n\ndata: {"choices":[{"delta":{"content":"stream"}}]}\n\ndata: [DONE]\n\n'
            return httpx.Response(200, content=sse.encode("utf-8"))
        return httpx.Response(200, json={"choices": [{"message": {"content": "OR sync"}}]})

    client = LLMClient(provider="openrouter", http_transport=httpx.MockTransport(handler))
    assert client.generate("sys", [{"role": "user", "content": "hi"}], stream=True) == "OR stream"
    assert client.last_call_meta is not None
    assert client.last_call_meta.provider_used == "openrouter"
    assert client.generate("sys", [{"role": "user", "content": "hi"}], stream=False) == "OR sync"


def test_deepseek_adapter_streaming_and_non_streaming(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-secret-key-888")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-chat")

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.deepseek.com/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer ds-secret-key-888"
        body = json.loads(request.read().decode("utf-8"))
        assert body["model"] == "deepseek-chat"
        if body["stream"]:
            sse = 'data: {"choices":[{"delta":{"content":"DS "}}]}\n\ndata: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
            return httpx.Response(200, content=sse.encode("utf-8"))
        return httpx.Response(200, json={"choices": [{"message": {"content": "DS sync"}}]})

    client = LLMClient(provider="deepseek", http_transport=httpx.MockTransport(handler))
    assert client.generate("sys", [{"role": "user", "content": "hi"}], stream=True) == "DS ok"
    assert client.last_call_meta is not None
    assert client.last_call_meta.provider_used == "deepseek"
    assert client.generate("sys", [{"role": "user", "content": "hi"}], stream=False) == "DS sync"


def test_gemini_adapter_streaming_and_non_streaming_uses_header_not_url_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "gem-secret-key-777")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-flash")

    def handler(request: httpx.Request) -> httpx.Response:
        assert "gem-secret-key-777" not in str(request.url)
        assert request.headers["x-goog-api-key"] == "gem-secret-key-777"
        body = json.loads(request.read().decode("utf-8"))
        assert body["system_instruction"]["parts"][0]["text"] == "sys"
        assert body["contents"][0]["role"] == "user"
        assert body["contents"][1]["role"] == "model"
        if "streamGenerateContent" in str(request.url):
            sse = (
                'data: {"candidates":[{"content":{"parts":[{"text":"Gem "}]}}]}\n\n'
                'data: {"candidates":[{"content":{"parts":[{"text":"SSE"}]}}]}\n\n'
            )
            return httpx.Response(200, content=sse.encode("utf-8"))
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "Gem sync"}]}}]},
        )

    msgs = [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "prev"},
        {"role": "user", "content": "check"},
    ]
    client = LLMClient(provider="gemini", http_transport=httpx.MockTransport(handler))
    assert client.generate("sys", msgs, stream=True) == "Gem SSE"
    assert client.last_call_meta is not None
    assert client.last_call_meta.provider_used == "gemini"
    assert client.generate("sys", msgs, stream=False) == "Gem sync"


def test_provider_errors_no_secret_leak_fallback_and_bounded_retries(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret_key = "sk-do-not-leak-this-secret-42"
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER_MODEL", "openai/gpt-4o-mini")
    monkeypatch.setenv("DEEPSEEK_API_KEY", secret_key)
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-chat")
    monkeypatch.setenv("GEMINI_API_KEY", secret_key)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-flash")

    # 1. Missing API key with fallback disabled fails cleanly
    client_no_key = LLMClient(provider="openrouter", fallback_order=[])
    with pytest.raises(LLMError):
        client_no_key.generate("sys", [{"role": "user", "content": "hi"}], stream=False)

    # 2. Unknown provider fails cleanly
    with pytest.raises(LLMError):
        LLMClient(provider="unknown_xyz", fallback_order=[]).generate("sys", [{"role": "user", "content": "hi"}], stream=False)

    # 3. Auth error (401) does not retry and falls back to configured secondary provider
    calls: list[str] = []

    def fallback_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if "deepseek" in request.url.host:
            return httpx.Response(401, json={"error": {"message": f"bad key {secret_key}"}})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "Gemini fallback ok"}]}}]})

    with caplog.at_level(logging.WARNING, logger="squadchat.llm"):
        client_fb = LLMClient(
            provider="deepseek",
            fallback_order=["gemini"],
            max_retries=2,
            http_transport=httpx.MockTransport(fallback_handler),
        )
        out = client_fb.generate("sys", [{"role": "user", "content": "hi"}], stream=False)

    assert out == "Gemini fallback ok"
    assert calls == ["api.deepseek.com", "generativelanguage.googleapis.com"]
    assert secret_key not in caplog.text

    # 4. Rate limit (429) retries boundedly then succeeds
    rl_attempts = 0

    def rl_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal rl_attempts
        rl_attempts += 1
        if rl_attempts == 1:
            return httpx.Response(429, json={"error": "rate limit"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "Recovered after 429"}}]})

    client_rl = LLMClient(
        provider="deepseek",
        fallback_order=[],
        max_retries=1,
        http_transport=httpx.MockTransport(rl_handler),
    )
    assert client_rl.generate("sys", [{"role": "user", "content": "hi"}], stream=False) == "Recovered after 429"
    assert rl_attempts == 2

    # 5. Malformed JSON response fails cleanly without leaking secrets
    def bad_json_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{not-valid-json")

    client_bad = LLMClient(
        provider="deepseek",
        fallback_order=[],
        max_retries=2,
        http_transport=httpx.MockTransport(bad_json_handler),
    )
    with pytest.raises(LLMError) as exc_info:
        client_bad.generate("sys", [{"role": "user", "content": "hi"}], stream=False)
    assert secret_key not in str(exc_info.value)


def test_fake_provider_never_falls_back_to_remote_and_pipeline_integration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = LLMClient(provider="fake", fallback_order=["openrouter", "gemini"])
    assert fake_client.fallback_order == ("fake",)

    # Mocked Gemini through AgentServicePipeline + ChatProcessingService
    monkeypatch.setenv("GEMINI_API_KEY", "gem-pipeline-test-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-flash")

    def pipeline_handler(request: httpx.Request) -> httpx.Response:
        if "streamGenerateContent" in str(request.url):
            sse = 'data: {"candidates":[{"content":{"parts":[{"text":"1. Checked auth gateway logs.\\n2. Verify upstream 502."}]}}]}\n\n'
            return httpx.Response(200, content=sse.encode("utf-8"))
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "1. Checked auth gateway logs.\n2. Verify upstream 502."}]}}]},
        )

    from main import AgentServicePipeline
    from orchestrator.embeddings import FakeEmbedder
    from squad_loader import load_io

    pipeline = AgentServicePipeline(
        embedder=FakeEmbedder(),
        llm_client=LLMClient(
            provider="gemini",
            fallback_order=[],
            http_transport=httpx.MockTransport(pipeline_handler),
        ),
    )
    turn_res = pipeline.process_turn(
        {
            "squad_id": "sq-1",
            "message": {
                "id": "m-gem-1",
                "squad_id": "sq-1",
                "sender_id": "u-1",
                "sender_name": "Alice",
                "role_title": "Owner",
                "text": "@tech-lead production 502 on auth gateway",
                "type": "message",
                "is_agent": False,
                "agent_id": None,
                "depth": 0,
                "created_at": "2026-11-27T00:00:00+00:00",
            },
            "recent": [],
            "agents": [pipeline.agents["tech-lead"].profile],
            "settings": load_io("local_source").default_settings(),
        },
        write_to_io=False,
    )
    assert turn_res["silenced"] is False
    assert turn_res["replies"][0]["agent"] == "tech-lead"
    assert "Checked auth gateway logs" in turn_res["replies"][0]["text"]
