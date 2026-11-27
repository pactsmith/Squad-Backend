"""Single LLM provider adapter for SquadChat Agent Service.

Supports:
- "fake" (default, deterministic, offline-safe for tests)
- "ollama" (local Ollama HTTP /api/chat)
- "openai_compat" (OpenAI-compatible HTTP /chat/completions)
- "openrouter" (OpenRouter /chat/completions)
- "deepseek" (DeepSeek /chat/completions)
- "gemini" (Google Gemini generateContent / streamGenerateContent)

Safety guarantees:
- Secrets and model names are read from environment variables (never hardcoded).
- Timeouts, bounded retries, and explicit fallback order are enforced per call.
- Full system prompts, chat history, and API keys are NEVER logged or included in errors.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Iterator, Mapping, Sequence

import httpx

logger = logging.getLogger("squadchat.llm")


class LLMError(RuntimeError):
    """Raised when an LLM provider call fails."""


class ProviderConfigError(LLMError):
    """Raised when a required provider setting (e.g. model name or API key) is missing."""


class ProviderAuthError(LLMError):
    """Raised when a provider rejects credentials (HTTP 401/403)."""


class ProviderRateLimitError(LLMError):
    """Raised when a provider rate-limits requests (HTTP 429)."""


class ProviderTimeoutError(LLMError):
    """Raised when a provider request times out."""


class ProviderResponseError(LLMError):
    """Raised when a provider returns a malformed, empty, or unexpected HTTP response."""


@dataclass(frozen=True)
class LLMCallMeta:
    provider_used: str
    model: str
    stream: bool
    latency_ms: float
    attempts: tuple[str, ...]


_OPENAI_STYLE_CONFIG: dict[str, dict[str, str]] = {
    "openai_compat": {
        "api_key_env": "OPENAI_COMPAT_API_KEY",
        "model_env": "OPENAI_COMPAT_MODEL",
        "base_url_env": "OPENAI_COMPAT_BASE_URL",
        "default_base_url": "",
        "label": "OpenAI-compatible",
    },
    "openrouter": {
        "api_key_env": "OPENROUTER_API_KEY",
        "model_env": "OPENROUTER_MODEL",
        "base_url_env": "OPENROUTER_BASE_URL",
        "default_base_url": "https://openrouter.ai/api/v1",
        "label": "OpenRouter",
    },
    "deepseek": {
        "api_key_env": "DEEPSEEK_API_KEY",
        "model_env": "DEEPSEEK_MODEL",
        "base_url_env": "DEEPSEEK_BASE_URL",
        "default_base_url": "https://api.deepseek.com/v1",
        "label": "DeepSeek",
    },
}


def _parse_fallback_order(primary: str, fallback_env: str | None) -> tuple[str, ...]:
    cleaned_primary = primary.strip().lower() or "fake"
    if cleaned_primary == "fake":
        return ("fake",)
    items = [cleaned_primary]
    if fallback_env:
        for part in fallback_env.split(","):
            cleaned = part.strip().lower()
            if cleaned and cleaned not in items:
                items.append(cleaned)
    return tuple(items)


def _validate_api_key(env_name: str, provider_name: str) -> str:
    api_key = os.getenv(env_name, "").strip()
    if not api_key or "placeholder" in api_key.lower():
        raise ProviderConfigError(
            f"{env_name} environment variable must be set to a valid key for {provider_name} provider"
        )
    return api_key


def _map_http_status_error(status_code: int, provider_label: str) -> LLMError:
    if status_code in (401, 403):
        return ProviderAuthError(f"{provider_label} authentication failed (HTTP {status_code})")
    if status_code == 429:
        return ProviderRateLimitError(f"{provider_label} rate limit exceeded (HTTP 429)")
    return ProviderResponseError(f"{provider_label} returned HTTP {status_code}")


class LLMClient:
    """Single adapter exposing generate(system, messages, stream=True) with provider fallback."""

    def __init__(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        fallback_order: Sequence[str] | None = None,
        timeout_sec: float | None = None,
        max_retries: int | None = None,
        http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        raw_provider = (provider or os.getenv("LLM_PROVIDER", "fake")).strip().lower() or "fake"
        if raw_provider == "fake":
            # Fake provider must never fall back to remote providers.
            self.fallback_order = ("fake",)
        elif fallback_order is not None:
            order: list[str] = [raw_provider]
            for p in fallback_order:
                c = p.strip().lower()
                if c and c not in order:
                    order.append(c)
            self.fallback_order = tuple(order)
        else:
            self.fallback_order = _parse_fallback_order(
                raw_provider,
                os.getenv("LLM_FALLBACK_ORDER", ""),
            )

        self.model_override = model.strip() if isinstance(model, str) and model.strip() else None
        raw_timeout = (
            float(timeout_sec)
            if timeout_sec is not None
            else float(os.getenv("LLM_TIMEOUT_SEC", "15.0"))
        )
        if raw_timeout <= 0:
            raise ProviderConfigError("timeout_sec must be positive")
        self.timeout_sec = raw_timeout

        raw_retries = (
            int(max_retries)
            if max_retries is not None
            else int(os.getenv("LLM_MAX_RETRIES", "0"))
        )
        self.max_retries = max(0, min(raw_retries, 3))
        self._transport = http_transport
        self.last_call_meta: LLMCallMeta | None = None

    def _make_http_client(self) -> httpx.Client:
        kwargs: dict[str, Any] = {"timeout": httpx.Timeout(self.timeout_sec)}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.Client(**kwargs)

    def _call_fake(
        self,
        system: str,
        messages: Sequence[Mapping[str, str]],
        stream: bool,
    ) -> tuple[str, str]:
        last_user = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                last_user = (m.get("content") or "").strip()
                break
        if not last_user and messages:
            last_user = (messages[-1].get("content") or "").strip()

        sys_low = system.lower()
        user_low = last_user.lower()

        if "[pass_test]" in user_low or (
            "allow 'pass'" in sys_low and any(tok in user_low for tok in ("joke", "lunch", "chai break"))
        ):
            return "pass", "fake-deterministic"

        if "mode=react" in sys_low:
            return "👀", "fake-deterministic"

        if "mode=suggest" in sys_low or "1-2 lines" in sys_low or "verbosity=terse" in sys_low:
            text = f"Suggestion: Check root cause and recent changes for: {last_user[:80]}."
        elif "verbosity=detailed" in sys_low:
            text = (
                f"Detailed analysis for ({last_user[:80]}):\n"
                "1. Inspect recent deployment/service logs and isolate the failing component.\n"
                "2. Check regression diffs or configuration changes in staging before live traffic.\n"
                "3. Prepare a rollback path and share verified metrics in the squad thread."
            )
        else:
            text = (
                f"Looked at your message ({last_user[:80]}).\n"
                "1. Verify service logs and recent PR diffs.\n"
                "2. Confirm reproduction and rollback readiness before patching."
            )
        return text, "fake-deterministic"

    def _call_ollama(
        self,
        system: str,
        messages: Sequence[Mapping[str, str]],
        stream: bool,
    ) -> tuple[str, str]:
        model = self.model_override or os.getenv("OLLAMA_MODEL", "").strip()
        if not model:
            raise ProviderConfigError("OLLAMA_MODEL environment variable is required for ollama provider")
        base_url = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
        payload = {
            "model": model,
            "stream": stream,
            "messages": [{"role": "system", "content": system}, *messages],
        }

        try:
            with self._make_http_client() as client:
                if not stream:
                    resp = client.post(f"{base_url}/api/chat", json=payload)
                    if resp.status_code >= 400:
                        raise _map_http_status_error(resp.status_code, "Ollama")
                    body = resp.json()
                    text = ((body.get("message") or {}).get("content") or "").strip()
                    if not text:
                        raise ProviderResponseError("Ollama returned empty content")
                    return text, model

                chunks: list[str] = []
                with client.stream("POST", f"{base_url}/api/chat", json=payload) as resp:
                    if resp.status_code >= 400:
                        raise _map_http_status_error(resp.status_code, "Ollama")
                    for line in resp.iter_lines():
                        if not line:
                            continue
                        data = json.loads(line)
                        part = (data.get("message") or {}).get("content", "")
                        if part:
                            chunks.append(part)
                        if data.get("done") is True:
                            break
                joined = "".join(chunks).strip()
                if not joined:
                    raise ProviderResponseError("Ollama stream returned empty content")
                return joined, model
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("Ollama request timed out") from exc
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as exc:
            raise ProviderResponseError("Ollama returned malformed response") from exc
        except httpx.HTTPError as exc:
            raise ProviderResponseError(f"Ollama transport error: {type(exc).__name__}") from exc

    def _call_openai_compat(
        self,
        system: str,
        messages: Sequence[Mapping[str, str]],
        stream: bool,
    ) -> tuple[str, str]:
        return self._call_openai_style("openai_compat", system, messages, stream)

    def _call_openai_style(
        self,
        provider_name: str,
        system: str,
        messages: Sequence[Mapping[str, str]],
        stream: bool,
    ) -> tuple[str, str]:
        cfg = _OPENAI_STYLE_CONFIG[provider_name]
        model = self.model_override or os.getenv(cfg["model_env"], "").strip()
        if not model:
            raise ProviderConfigError(
                f"{cfg['model_env']} environment variable is required for {provider_name} provider"
            )
        api_key = _validate_api_key(cfg["api_key_env"], provider_name)
        base_url = (os.getenv(cfg["base_url_env"], cfg["default_base_url"]) or "").strip().rstrip("/")
        if not base_url:
            raise ProviderConfigError(f"{cfg['base_url_env']} environment variable is required")

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "stream": stream,
            "messages": [{"role": "system", "content": system}, *messages],
        }
        label = cfg["label"]

        try:
            with self._make_http_client() as client:
                if not stream:
                    resp = client.post(f"{base_url}/chat/completions", headers=headers, json=payload)
                    if resp.status_code >= 400:
                        raise _map_http_status_error(resp.status_code, label)
                    body = resp.json()
                    choices = body.get("choices")
                    if not isinstance(choices, list) or not choices:
                        raise ProviderResponseError(f"{label} returned missing choices")
                    text = ((choices[0].get("message") or {}).get("content") or "").strip()
                    if not text:
                        raise ProviderResponseError(f"{label} returned empty content")
                    return text, model

                chunks: list[str] = []
                with client.stream("POST", f"{base_url}/chat/completions", headers=headers, json=payload) as resp:
                    if resp.status_code >= 400:
                        raise _map_http_status_error(resp.status_code, label)
                    for line in resp.iter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            break
                        data = json.loads(raw)
                        choices = data.get("choices") or []
                        if choices:
                            delta = choices[0].get("delta") or {}
                            part = delta.get("content") or ""
                            if part:
                                chunks.append(part)
                joined = "".join(chunks).strip()
                if not joined:
                    raise ProviderResponseError(f"{label} stream returned empty content")
                return joined, model
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(f"{label} request timed out") from exc
        except (json.JSONDecodeError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ProviderResponseError(f"{label} returned malformed response") from exc
        except httpx.HTTPError as exc:
            raise ProviderResponseError(f"{label} transport error: {type(exc).__name__}") from exc

    def _call_gemini(
        self,
        system: str,
        messages: Sequence[Mapping[str, str]],
        stream: bool,
    ) -> tuple[str, str]:
        model = self.model_override or os.getenv("GEMINI_MODEL", "").strip()
        if not model:
            raise ProviderConfigError("GEMINI_MODEL environment variable is required for gemini provider")
        api_key = _validate_api_key("GEMINI_API_KEY", "gemini")
        base_url = os.getenv(
            "GEMINI_BASE_URL",
            "https://generativelanguage.googleapis.com/v1beta",
        ).strip().rstrip("/")

        contents = []
        for msg in messages:
            role = "model" if msg.get("role") == "assistant" else "user"
            content_text = (msg.get("content") or "").strip()
            if content_text:
                contents.append({"role": role, "parts": [{"text": content_text}]})
        if not contents:
            contents.append({"role": "user", "parts": [{"text": ""}]})

        payload: dict[str, Any] = {"contents": contents}
        if system.strip():
            payload["system_instruction"] = {"parts": [{"text": system}]}

        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }
        endpoint = (
            f"{base_url}/models/{model}:streamGenerateContent?alt=sse"
            if stream
            else f"{base_url}/models/{model}:generateContent"
        )

        def _extract_candidate_text(body: Mapping[str, Any]) -> str:
            candidates = body.get("candidates")
            if not isinstance(candidates, list) or not candidates:
                return ""
            parts = ((candidates[0].get("content") or {}).get("parts")) or []
            return "".join(str(p.get("text") or "") for p in parts if isinstance(p, Mapping))

        try:
            with self._make_http_client() as client:
                if not stream:
                    resp = client.post(endpoint, headers=headers, json=payload)
                    if resp.status_code >= 400:
                        raise _map_http_status_error(resp.status_code, "Gemini")
                    body = resp.json()
                    text = _extract_candidate_text(body).strip()
                    if not text:
                        raise ProviderResponseError("Gemini returned empty content")
                    return text, model

                chunks: list[str] = []
                with client.stream("POST", endpoint, headers=headers, json=payload) as resp:
                    if resp.status_code >= 400:
                        raise _map_http_status_error(resp.status_code, "Gemini")
                    for line in resp.iter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            break
                        data = json.loads(raw)
                        part_text = _extract_candidate_text(data)
                        if part_text:
                            chunks.append(part_text)
                joined = "".join(chunks).strip()
                if not joined:
                    raise ProviderResponseError("Gemini stream returned empty content")
                return joined, model
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("Gemini request timed out") from exc
        except (json.JSONDecodeError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ProviderResponseError("Gemini returned malformed response") from exc
        except httpx.HTTPError as exc:
            raise ProviderResponseError(f"Gemini transport error: {type(exc).__name__}") from exc

    def _invoke_provider_once(
        self,
        provider: str,
        system: str,
        messages: Sequence[Mapping[str, str]],
        stream: bool,
    ) -> tuple[str, str]:
        if provider == "fake":
            return self._call_fake(system, messages, stream)
        if provider == "ollama":
            return self._call_ollama(system, messages, stream)
        if provider == "openai_compat":
            return self._call_openai_compat(system, messages, stream)
        if provider in _OPENAI_STYLE_CONFIG:
            return self._call_openai_style(provider, system, messages, stream)
        if provider == "gemini":
            return self._call_gemini(system, messages, stream)
        raise ProviderConfigError(f"Unsupported LLM provider: {provider}")

    @staticmethod
    def _is_retryable_exception(exc: LLMError) -> bool:
        if isinstance(exc, (ProviderTimeoutError, ProviderRateLimitError)):
            return True
        if isinstance(exc, ProviderResponseError) and "HTTP 5" in str(exc):
            return True
        return False

    def generate(
        self,
        system: str,
        messages: Sequence[Mapping[str, str]],
        stream: bool = True,
    ) -> str:
        """Generate a completion using configured fallback order and redact prompt content from INFO logs."""
        started = time.perf_counter()
        attempts: list[str] = []
        errors: list[str] = []

        for provider in self.fallback_order:
            max_tries = 1 + (0 if provider == "fake" else self.max_retries)
            for attempt_num in range(max_tries):
                attempts.append(provider)
                try:
                    text, model = self._invoke_provider_once(provider, system, messages, stream)
                    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
                    self.last_call_meta = LLMCallMeta(
                        provider_used=provider,
                        model=model,
                        stream=stream,
                        latency_ms=elapsed_ms,
                        attempts=tuple(attempts),
                    )
                    # Never log full prompt, chat history, or API keys at INFO level
                    logger.info(
                        "llm.generate status=ok provider=%s model=%s stream=%s msg_count=%d latency_ms=%.2f",
                        provider,
                        model,
                        stream,
                        len(messages),
                        elapsed_ms,
                    )
                    return text
                except LLMError as exc:
                    if attempt_num + 1 < max_tries and self._is_retryable_exception(exc):
                        logger.warning(
                            "llm.generate status=retry provider=%s attempt=%d reason=%s",
                            provider,
                            attempt_num + 1,
                            type(exc).__name__,
                        )
                        continue
                    errors.append(f"{provider}: {type(exc).__name__}")
                    logger.warning(
                        "llm.generate status=fallback provider=%s reason=%s",
                        provider,
                        type(exc).__name__,
                    )
                    break

        raise LLMError("All LLM providers failed: " + "; ".join(errors))

    def generate_stream(
        self,
        system: str,
        messages: Sequence[Mapping[str, str]],
    ) -> Iterator[str]:
        """Yield generated text (uses underlying generate(..., stream=True))."""
        yield self.generate(system, messages, stream=True)
