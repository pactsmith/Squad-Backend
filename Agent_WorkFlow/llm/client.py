"""Single LLM provider adapter for SquadChat Agent Service.

Supports:
- "fake" (default, deterministic, offline-safe for tests)
- "ollama" (local Ollama HTTP /api/chat)
- "openai_compat" (OpenAI-compatible HTTP /chat/completions for Groq, OpenRouter, etc.)

Safety guarantees:
- Model names are read strictly from environment variables (never hardcoded).
- Timeouts and provider fallback order are enforced per call.
- Full system prompts and chat history are NEVER logged at INFO level.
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
    """Raised when all configured LLM providers fail."""


class ProviderConfigError(LLMError):
    """Raised when a required provider setting (e.g. model name or API key) is missing."""


@dataclass(frozen=True)
class LLMCallMeta:
    provider_used: str
    model: str
    stream: bool
    latency_ms: float
    attempts: tuple[str, ...]


def _parse_fallback_order(primary: str, fallback_env: str | None) -> tuple[str, ...]:
    items = [primary.strip().lower()] if primary.strip() else []
    if fallback_env:
        for part in fallback_env.split(","):
            cleaned = part.strip().lower()
            if cleaned and cleaned not in items:
                items.append(cleaned)
    if not items:
        items.append("fake")
    return tuple(items)


class LLMClient:
    """Single adapter exposing generate(system, messages, stream=True) with provider fallback."""

    def __init__(
        self,
        *,
        provider: str | None = None,
        fallback_order: Sequence[str] | None = None,
        timeout_sec: float | None = None,
        http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        raw_provider = (provider or os.getenv("LLM_PROVIDER", "fake")).strip().lower()
        if fallback_order is not None:
            order: list[str] = []
            for p in [raw_provider, *fallback_order]:
                c = p.strip().lower()
                if c and c not in order:
                    order.append(c)
            self.fallback_order = tuple(order)
        else:
            self.fallback_order = _parse_fallback_order(
                raw_provider,
                os.getenv("LLM_FALLBACK_ORDER", "fake"),
            )

        self.timeout_sec = (
            float(timeout_sec)
            if timeout_sec is not None
            else float(os.getenv("LLM_TIMEOUT_SEC", "15.0"))
        )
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

        # Respect domain pass instructions deterministically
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
        model = os.getenv("OLLAMA_MODEL", "").strip()
        if not model:
            raise ProviderConfigError("OLLAMA_MODEL environment variable is required for ollama provider")
        base_url = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
        payload = {
            "model": model,
            "stream": stream,
            "messages": [{"role": "system", "content": system}, *messages],
        }

        with self._make_http_client() as client:
            if not stream:
                resp = client.post(f"{base_url}/api/chat", json=payload)
                resp.raise_for_status()
                body = resp.json()
                text = (body.get("message") or {}).get("content", "").strip()
                if not text:
                    raise LLMError("Ollama returned empty content")
                return text, model

            chunks: list[str] = []
            with client.stream("POST", f"{base_url}/api/chat", json=payload) as resp:
                resp.raise_for_status()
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
                raise LLMError("Ollama stream returned empty content")
            return joined, model

    def _call_openai_compat(
        self,
        system: str,
        messages: Sequence[Mapping[str, str]],
        stream: bool,
    ) -> tuple[str, str]:
        model = os.getenv("OPENAI_COMPAT_MODEL", "").strip()
        if not model:
            raise ProviderConfigError(
                "OPENAI_COMPAT_MODEL environment variable is required for openai_compat provider"
            )
        api_key = os.getenv("OPENAI_COMPAT_API_KEY", "").strip()
        if not api_key or "placeholder" in api_key.lower():
            raise ProviderConfigError(
                "OPENAI_COMPAT_API_KEY environment variable must be set to a real key for openai_compat provider"
            )
        base_url = os.getenv("OPENAI_COMPAT_BASE_URL", "").strip().rstrip("/")
        if not base_url:
            raise ProviderConfigError("OPENAI_COMPAT_BASE_URL environment variable is required")

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "stream": stream,
            "messages": [{"role": "system", "content": system}, *messages],
        }

        with self._make_http_client() as client:
            if not stream:
                resp = client.post(f"{base_url}/chat/completions", headers=headers, json=payload)
                resp.raise_for_status()
                body = resp.json()
                choices = body.get("choices") or []
                text = ((choices[0].get("message") or {}).get("content", "") if choices else "").strip()
                if not text:
                    raise LLMError("OpenAI-compatible provider returned empty content")
                return text, model

            chunks: list[str] = []
            with client.stream("POST", f"{base_url}/chat/completions", headers=headers, json=payload) as resp:
                resp.raise_for_status()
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
                raise LLMError("OpenAI-compatible stream returned empty content")
            return joined, model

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
            attempts.append(provider)
            try:
                if provider == "fake":
                    text, model = self._call_fake(system, messages, stream)
                elif provider == "ollama":
                    text, model = self._call_ollama(system, messages, stream)
                elif provider == "openai_compat":
                    text, model = self._call_openai_compat(system, messages, stream)
                else:
                    raise ProviderConfigError(f"Unsupported LLM provider: {provider}")

                elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
                self.last_call_meta = LLMCallMeta(
                    provider_used=provider,
                    model=model,
                    stream=stream,
                    latency_ms=elapsed_ms,
                    attempts=tuple(attempts),
                )
                # Never log full prompt or message contents at INFO level
                logger.info(
                    "llm.generate status=ok provider=%s model=%s stream=%s msg_count=%d latency_ms=%.2f",
                    provider,
                    model,
                    stream,
                    len(messages),
                    elapsed_ms,
                )
                return text
            except (ProviderConfigError, httpx.HTTPError, httpx.TimeoutException, LLMError, json.JSONDecodeError) as exc:
                errors.append(f"{provider}: {type(exc).__name__}")
                logger.warning(
                    "llm.generate status=fallback provider=%s reason=%s",
                    provider,
                    type(exc).__name__,
                )

        raise LLMError("All LLM providers failed: " + "; ".join(errors))

    def generate_stream(
        self,
        system: str,
        messages: Sequence[Mapping[str, str]],
    ) -> Iterator[str]:
        """Yield generated text (uses underlying generate(..., stream=True))."""
        yield self.generate(system, messages, stream=True)
