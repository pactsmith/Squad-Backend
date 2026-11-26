"""Supabase writer for public.messages (migrations 002 & 009) with strict DRY_RUN=true default.

Safety rules:
- DRY_RUN defaults to true.
- Refuses any live HTTP write unless BOTH DRY_RUN=false AND ALLOW_SUPABASE_WRITE=true.
- Uses real public.messages columns only (no client_message_id or depth columns).
- Derives idempotency deterministically from (agent_id, trigger_message_id) as messages.id.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

import httpx

from squad_loader import load_io

compute_backoff_delay = load_io("supabase_listener").compute_backoff_delay

logger = logging.getLogger("squadchat.io.writer")


class WriteRefusedError(PermissionError):
    """Raised when a live Supabase write is attempted without explicit DRY_RUN=false + ALLOW_SUPABASE_WRITE=true."""


@dataclass(frozen=True)
class WriteResult:
    written: bool
    dry_run: bool
    duplicate: bool
    message_id: str
    payload: dict[str, Any]
    reason: str


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _is_placeholder(val: str) -> bool:
    low = val.strip().lower()
    return not low or "placeholder" in low or "your-project-ref" in low


def make_deterministic_message_id(agent_id: str, trigger_message_id: str) -> str:
    """Derive an idempotent public.messages.id from agent_id and trigger_message_id."""
    safe_agent = re.sub(r"[^a-zA-Z0-9_-]", "-", agent_id).strip("-")
    safe_trig = re.sub(r"[^a-zA-Z0-9_-]", "-", trigger_message_id).strip("-")
    candidate = f"agent-{safe_agent}-{safe_trig}"
    if len(candidate) <= 100:
        return candidate
    digest = hashlib.sha256(f"{agent_id}:{trigger_message_id}".encode("utf-8")).hexdigest()[:16]
    return f"agent-{safe_agent[:32]}-{digest}"


def build_message_row(
    *,
    squad_id: str,
    agent_id: str,
    agent_name: str,
    agent_role: str,
    agent_type: str,
    text: str,
    trigger_message: Mapping[str, Any],
    created_at: str | None = None,
) -> dict[str, Any]:
    """Build a row dictionary matching real public.messages columns (migrations 002 + 009)."""
    trigger_id = str(trigger_message["id"])
    row_id = make_deterministic_message_id(agent_id, trigger_id)
    ts = created_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    reply_to_payload = {
        "id": trigger_id,
        "sender_id": str(trigger_message.get("sender_id") or ""),
        "sender_name": str(trigger_message.get("sender_name") or ""),
        "is_agent": bool(trigger_message.get("is_agent", False)),
    }

    return {
        "id": row_id,
        "squad_id": squad_id,
        "sender_id": agent_id,
        "sender_name": agent_name,
        "role_title": agent_role,
        "text": text,
        "type": "message",
        "is_agent": True,
        "agent_id": agent_id,
        "agent_type": agent_type,
        "tool_used": None,
        "reactions": {},
        "reply_to": reply_to_payload,
        "created_at": ts,
    }


class SupabaseWriter:
    """Idempotent Supabase messages writer honoring DRY_RUN=true default and explicit opt-in."""

    def __init__(
        self,
        *,
        dry_run: bool | None = None,
        allow_write: bool | None = None,
        supabase_url: str | None = None,
        service_key: str | None = None,
        timeout_sec: float = 10.0,
        http_transport: httpx.BaseTransport | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.dry_run = _env_bool("DRY_RUN", True) if dry_run is None else dry_run
        self.allow_write = _env_bool("ALLOW_SUPABASE_WRITE", False) if allow_write is None else allow_write
        self.supabase_url = (supabase_url if supabase_url is not None else os.getenv("SUPABASE_URL", "")).rstrip("/")
        self.service_key = service_key if service_key is not None else os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
        self.timeout_sec = timeout_sec
        self._transport = http_transport
        self._sleep = sleep_fn

    def write_reply(
        self,
        *,
        squad_id: str,
        agent_id: str,
        agent_name: str,
        agent_role: str,
        agent_type: str,
        text: str,
        trigger_message: Mapping[str, Any],
        max_retries: int = 2,
    ) -> WriteResult:
        row = build_message_row(
            squad_id=squad_id,
            agent_id=agent_id,
            agent_name=agent_name,
            agent_role=agent_role,
            agent_type=agent_type,
            text=text,
            trigger_message=trigger_message,
        )

        if self.dry_run:
            # Never log secret keys or full message body at INFO
            logger.info(
                "supabase_writer DRY_RUN would_insert id=%s squad_id=%s agent_id=%s agent_type=%s",
                row["id"],
                squad_id,
                agent_id,
                agent_type,
            )
            return WriteResult(
                written=False,
                dry_run=True,
                duplicate=False,
                message_id=row["id"],
                payload=row,
                reason="dry_run_default",
            )

        if not self.allow_write:
            raise WriteRefusedError(
                "Refusing live Supabase write: ALLOW_SUPABASE_WRITE=true must be explicitly set alongside DRY_RUN=false"
            )

        if _is_placeholder(self.supabase_url) or _is_placeholder(self.service_key):
            raise WriteRefusedError(
                "Refusing live Supabase write: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be real non-placeholder env values"
            )

        headers = {
            "apikey": self.service_key,
            "Authorization": f"Bearer {self.service_key}",
            "Content-Type": "application/json",
            # Idempotent insert on primary key public.messages(id)
            "Prefer": "resolution=ignore-duplicates,return=representation",
        }
        client_kwargs: dict[str, Any] = {"timeout": httpx.Timeout(self.timeout_sec)}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        last_exc: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                with httpx.Client(**client_kwargs) as client:
                    resp = client.post(
                        f"{self.supabase_url}/rest/v1/messages?on_conflict=id",
                        headers=headers,
                        json=row,
                    )
                    if resp.status_code == 409:
                        return WriteResult(
                            written=False,
                            dry_run=False,
                            duplicate=True,
                            message_id=row["id"],
                            payload=row,
                            reason="idempotent_duplicate_409",
                        )
                    resp.raise_for_status()
                    inserted = resp.json() if resp.content else [row]
                    is_dup = isinstance(inserted, list) and len(inserted) == 0
                    return WriteResult(
                        written=not is_dup,
                        dry_run=False,
                        duplicate=is_dup,
                        message_id=row["id"],
                        payload=row,
                        reason="idempotent_duplicate_ignored" if is_dup else "inserted",
                    )
            except (httpx.HTTPError, httpx.TimeoutException) as exc:
                last_exc = exc
                if attempt >= max_retries:
                    break
                self._sleep(compute_backoff_delay(attempt, base_sec=1.0))

        assert last_exc is not None
        raise last_exc
