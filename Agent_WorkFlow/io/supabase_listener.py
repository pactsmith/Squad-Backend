"""Mock-tested Supabase listener reading public.messages matching migrations 002, 009, 011."""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Callable, Mapping, Sequence

import httpx

from squad_loader import load_io

_local_src = load_io("local_source")
default_agent_configs = _local_src.default_agent_configs
default_settings = _local_src.default_settings
MessageSource = load_io("source").MessageSource

logger = logging.getLogger("squadchat.io.listener")


def compute_backoff_delay(attempt: int, *, base_sec: float = 1.0, max_sec: float = 30.0) -> float:
    """Compute bounded exponential backoff delay in seconds."""
    if attempt <= 0:
        return base_sec
    return min(max_sec, base_sec * (2.0 ** min(attempt, 10)))


def _is_placeholder(val: str) -> bool:
    low = val.strip().lower()
    return not low or "placeholder" in low or "your-project-ref" in low


def normalize_supabase_message_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Map a real public.messages row (migrations 002 + 009) into decision_input message shape."""
    is_agent = bool(row.get("is_agent", False))
    reply_to = row.get("reply_to")
    normalized_reply: dict[str, Any] | None = None
    if isinstance(reply_to, Mapping) and reply_to.get("id"):
        normalized_reply = {
            "id": str(reply_to["id"]),
            **({"sender_id": str(reply_to["sender_id"])} if reply_to.get("sender_id") else {}),
            **({"sender_name": str(reply_to["sender_name"])} if reply_to.get("sender_name") else {}),
            **({"is_agent": bool(reply_to["is_agent"])} if "is_agent" in reply_to else {}),
            **({"agent_id": reply_to["agent_id"]} if "agent_id" in reply_to else {}),
            **({"text": reply_to["text"]} if "text" in reply_to else {}),
        }

    return {
        "id": str(row["id"]),
        "squad_id": str(row["squad_id"]),
        "sender_id": str(row["sender_id"]),
        "sender_name": str(row["sender_name"]),
        "role_title": str(row.get("role_title") or "Software Engineer"),
        "text": row.get("text"),
        "type": str(row.get("type") or "message"),
        "is_agent": is_agent,
        "agent_id": row.get("agent_id"),
        "agent_type": row.get("agent_type"),
        "reply_to": normalized_reply,
        "reactions": dict(row.get("reactions") or {}),
        "depth": 1 if is_agent else 0,
        "created_at": str(row["created_at"]),
    }


class SupabaseListener(MessageSource):
    """Polls public.messages via Supabase REST using idx_messages_squad_created_desc (migration 011)."""

    def __init__(
        self,
        *,
        squad_id: str,
        supabase_url: str | None = None,
        service_key: str | None = None,
        agents: Sequence[dict[str, Any]] | None = None,
        settings: Mapping[str, Any] | None = None,
        poll_interval_sec: float | None = None,
        timeout_sec: float = 10.0,
        http_transport: httpx.BaseTransport | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.squad_id = squad_id
        self.supabase_url = (supabase_url if supabase_url is not None else os.getenv("SUPABASE_URL", "")).rstrip("/")
        self.service_key = service_key if service_key is not None else os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
        self.agents = list(agents) if agents is not None else default_agent_configs()
        self.settings = dict(settings) if settings is not None else default_settings()
        self.poll_interval_sec = (
            float(poll_interval_sec)
            if poll_interval_sec is not None
            else float(os.getenv("POLL_INTERVAL_SEC", "2.0"))
        )
        self.timeout_sec = timeout_sec
        self._transport = http_transport
        self._sleep = sleep_fn
        self.last_seen_created_at: str | None = None

    def _validate_config(self) -> None:
        if _is_placeholder(self.supabase_url) or _is_placeholder(self.service_key):
            raise RuntimeError(
                "SupabaseListener requires non-placeholder SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY from env"
            )

    def poll_once(self, *, limit: int = 25) -> list[dict[str, Any]]:
        self._validate_config()
        select_cols = (
            "id,squad_id,sender_id,sender_name,role_title,text,type,"
            "is_agent,agent_id,agent_type,reactions,reply_to,created_at"
        )
        params: dict[str, str] = {
            "select": select_cols,
            "squad_id": f"eq.{self.squad_id}",
            "order": "created_at.asc",
            "limit": str(limit),
        }
        if self.last_seen_created_at:
            params["created_at"] = f"gt.{self.last_seen_created_at}"

        headers = {
            "apikey": self.service_key,
            "Authorization": f"Bearer {self.service_key}",
        }
        client_kwargs: dict[str, Any] = {"timeout": httpx.Timeout(self.timeout_sec)}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        with httpx.Client(**client_kwargs) as client:
            resp = client.get(f"{self.supabase_url}/rest/v1/messages", params=params, headers=headers)
            resp.raise_for_status()
            rows = resp.json()

        normalized = [normalize_supabase_message_row(r) for r in rows]
        if normalized:
            self.last_seen_created_at = normalized[-1]["created_at"]

        turns: list[dict[str, Any]] = []
        for idx, msg in enumerate(normalized):
            turns.append(
                {
                    "squad_id": self.squad_id,
                    "message": msg,
                    "recent": normalized[:idx],
                    "agents": self.agents,
                    "settings": self.settings,
                }
            )
        return turns

    def fetch_turns_with_backoff(self, *, max_retries: int = 3, base_sec: float = 1.0) -> list[dict[str, Any]]:
        """Fetch turns retrying transient network/5xx errors with exponential backoff."""
        last_exc: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                return self.poll_once()
            except (httpx.HTTPError, httpx.TimeoutException) as exc:
                last_exc = exc
                if attempt >= max_retries:
                    break
                delay = compute_backoff_delay(attempt, base_sec=base_sec)
                logger.warning("supabase_listener retry attempt=%d delay_sec=%.1f err=%s", attempt + 1, delay, type(exc).__name__)
                self._sleep(delay)
        assert last_exc is not None
        raise last_exc

    def fetch_turns(self) -> list[dict[str, Any]]:
        return self.fetch_turns_with_backoff()
