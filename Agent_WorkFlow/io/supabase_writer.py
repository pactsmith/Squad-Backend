"""Supabase writer for public.messages, agent_runs, and agent_decision_shadow_logs.

Safety rules:
- DRY_RUN defaults to true.
- Refuses any live HTTP write unless BOTH DRY_RUN=false AND ALLOW_SUPABASE_WRITE=true.
- Uses real public.messages columns only (no client_message_id or depth columns).
- Derives idempotency deterministically from (agent_id, trigger_message_id) as messages.id.
- Never stores raw message text in agent_decision_shadow_logs (SHA-256 text_hash only).
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

import httpx

from squad_loader import load_io

_listener_mod = load_io("supabase_listener")
compute_backoff_delay = _listener_mod.compute_backoff_delay
is_missing_relation_error = _listener_mod.is_missing_relation_error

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


@dataclass(frozen=True)
class TableWriteResult:
    written: bool
    dry_run: bool
    table: str
    record_id: str | None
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


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _hash_text(text: str | None) -> str:
    return hashlib.sha256((text or "").strip().encode("utf-8")).hexdigest()


def _is_unknown_column_error(exc: httpx.HTTPStatusError) -> bool:
    resp = exc.response
    if resp is None or resp.status_code not in (400, 404):
        return False
    body = (resp.text or "").lower()
    return "pgrst204" in body or "could not find the" in body or "column" in body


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
    ts = created_at or _utc_now_iso()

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
    """Idempotent Supabase writer honoring DRY_RUN=true default and explicit opt-in."""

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
        self._missing_tables: set[str] = set()
        self._extended_shadow_cols_unsupported = False

    def _require_live_write_permission(self) -> None:
        if not self.allow_write:
            raise WriteRefusedError(
                "Refusing live Supabase write: ALLOW_SUPABASE_WRITE=true must be explicitly set alongside DRY_RUN=false"
            )
        if _is_placeholder(self.supabase_url) or _is_placeholder(self.service_key):
            raise WriteRefusedError(
                "Refusing live Supabase write: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be real non-placeholder env values"
            )

    def _headers(self, *, prefer: str = "return=representation") -> dict[str, str]:
        return {
            "apikey": self.service_key,
            "Authorization": f"Bearer {self.service_key}",
            "Content-Type": "application/json",
            "Prefer": prefer,
        }

    def _make_client(self) -> httpx.Client:
        kwargs: dict[str, Any] = {"timeout": httpx.Timeout(self.timeout_sec)}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.Client(**kwargs)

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

        self._require_live_write_permission()
        headers = self._headers(prefer="resolution=ignore-duplicates,return=representation")

        last_exc: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                with self._make_client() as client:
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

    def create_agent_run(
        self,
        *,
        run_id: str | None = None,
        squad_id: str,
        trigger_message_id: str,
        agent_id: str,
        mode: str,
        status: str = "queued",
        reason_code: str | None = None,
        llm_provider: str | None = None,
        created_at: str | None = None,
    ) -> TableWriteResult:
        """Insert an agent_runs row (default status='queued'), honoring DRY_RUN."""
        rid = run_id or str(uuid.uuid4())
        payload: dict[str, Any] = {
            "id": rid,
            "squad_id": squad_id,
            "trigger_message_id": trigger_message_id,
            "agent_id": agent_id,
            "mode": mode,
            "status": status,
            "reason_code": reason_code,
            "llm_provider": llm_provider,
            "created_at": created_at or _utc_now_iso(),
        }
        if self.dry_run:
            logger.info(
                "supabase_writer DRY_RUN agent_runs_insert id=%s squad_id=%s agent_id=%s status=%s",
                rid,
                squad_id,
                agent_id,
                status,
            )
            return TableWriteResult(
                written=False,
                dry_run=True,
                table="agent_runs",
                record_id=rid,
                payload=payload,
                reason="dry_run_default",
            )

        self._require_live_write_permission()
        if "agent_runs" in self._missing_tables:
            return TableWriteResult(False, False, "agent_runs", rid, payload, "missing_table_skipped")

        try:
            with self._make_client() as client:
                resp = client.post(
                    f"{self.supabase_url}/rest/v1/agent_runs",
                    headers=self._headers(),
                    json=payload,
                )
                resp.raise_for_status()
            return TableWriteResult(True, False, "agent_runs", rid, payload, "inserted")
        except httpx.HTTPStatusError as exc:
            if is_missing_relation_error(exc):
                self._missing_tables.add("agent_runs")
                logger.warning("agent_runs table missing; skipping agent_runs writes")
                return TableWriteResult(False, False, "agent_runs", rid, payload, "missing_table_skipped")
            raise

    def update_agent_run(
        self,
        run_id: str,
        *,
        status: str,
        mode: str | None = None,
        reason_code: str | None = None,
        latency_ms: float | None = None,
        error_code: str | None = None,
        llm_provider: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        total_tokens: int | None = None,
        reply_message_id: str | None = None,
        finished_at: str | None = None,
    ) -> TableWriteResult:
        """Transition an agent_runs row (thinking -> replied/silenced/failed/cancelled), honoring DRY_RUN."""
        payload: dict[str, Any] = {"status": status}
        if mode is not None:
            payload["mode"] = mode
        if reason_code is not None:
            payload["reason_code"] = reason_code
        if latency_ms is not None:
            payload["latency_ms"] = round(float(latency_ms), 3)
        if error_code is not None:
            payload["error_code"] = error_code
        if llm_provider is not None:
            payload["llm_provider"] = llm_provider
        if prompt_tokens is not None:
            payload["prompt_tokens"] = prompt_tokens
        if completion_tokens is not None:
            payload["completion_tokens"] = completion_tokens
        if total_tokens is not None:
            payload["total_tokens"] = total_tokens
        if reply_message_id is not None:
            payload["reply_message_id"] = reply_message_id
        if status in ("replied", "silenced", "failed", "cancelled"):
            payload["finished_at"] = finished_at or _utc_now_iso()

        if self.dry_run:
            logger.info("supabase_writer DRY_RUN agent_runs_update id=%s status=%s", run_id, status)
            return TableWriteResult(False, True, "agent_runs", run_id, payload, "dry_run_default")

        self._require_live_write_permission()
        if "agent_runs" in self._missing_tables:
            return TableWriteResult(False, False, "agent_runs", run_id, payload, "missing_table_skipped")

        try:
            with self._make_client() as client:
                resp = client.patch(
                    f"{self.supabase_url}/rest/v1/agent_runs",
                    params={"id": f"eq.{run_id}"},
                    headers=self._headers(),
                    json=payload,
                )
                resp.raise_for_status()
            return TableWriteResult(True, False, "agent_runs", run_id, payload, "updated")
        except httpx.HTTPStatusError as exc:
            if is_missing_relation_error(exc):
                self._missing_tables.add("agent_runs")
                logger.warning("agent_runs table missing; skipping agent_runs updates")
                return TableWriteResult(False, False, "agent_runs", run_id, payload, "missing_table_skipped")
            raise

    def write_shadow_log(
        self,
        *,
        message_id: str,
        squad_id: str,
        message_text: str | None,
        intent: str | None,
        scores: Mapping[str, Any],
        chosen_mode: str,
        agent_id: str | None,
        reason: str,
        latency_ms: float,
        run_id: str | None = None,
        rule_hit: str | None = None,
        confidence: float | None = None,
        urgency: str | None = None,
        trace_id: str | None = None,
        created_at: str | None = None,
    ) -> TableWriteResult:
        """Write hash-only decision record to agent_decision_shadow_logs, honoring DRY_RUN."""
        base_payload: dict[str, Any] = {
            "squad_id": squad_id,
            "message_id": message_id,
            "text_hash": _hash_text(message_text),
            "intent": intent or "unknown",
            "scores": dict(scores),
            "chosen_mode": chosen_mode,
            "agent_id": agent_id,
            "reason": reason,
            "latency_ms": round(float(latency_ms), 3),
            "created_at": created_at or _utc_now_iso(),
        }
        payload = dict(base_payload)
        if not self._extended_shadow_cols_unsupported:
            if run_id is not None:
                payload["run_id"] = run_id
            if rule_hit is not None:
                payload["rule_hit"] = rule_hit
            if confidence is not None:
                payload["confidence"] = float(confidence)
            if urgency is not None:
                payload["urgency"] = urgency
            if trace_id is not None:
                payload["trace_id"] = trace_id

        if self.dry_run:
            logger.info(
                "supabase_writer DRY_RUN shadow_log_insert squad_id=%s message_id=%s mode=%s",
                squad_id,
                message_id,
                chosen_mode,
            )
            return TableWriteResult(
                written=False,
                dry_run=True,
                table="agent_decision_shadow_logs",
                record_id=message_id,
                payload=payload,
                reason="dry_run_default",
            )

        self._require_live_write_permission()
        if "agent_decision_shadow_logs" in self._missing_tables:
            return TableWriteResult(
                False, False, "agent_decision_shadow_logs", message_id, payload, "missing_table_skipped"
            )

        try:
            with self._make_client() as client:
                resp = client.post(
                    f"{self.supabase_url}/rest/v1/agent_decision_shadow_logs",
                    headers=self._headers(),
                    json=payload,
                )
                resp.raise_for_status()
            return TableWriteResult(True, False, "agent_decision_shadow_logs", message_id, payload, "inserted")
        except httpx.HTTPStatusError as exc:
            if is_missing_relation_error(exc):
                self._missing_tables.add("agent_decision_shadow_logs")
                logger.warning("agent_decision_shadow_logs table missing; skipping DB shadow log writes")
                return TableWriteResult(
                    False, False, "agent_decision_shadow_logs", message_id, payload, "missing_table_skipped"
                )
            if not self._extended_shadow_cols_unsupported and _is_unknown_column_error(exc):
                self._extended_shadow_cols_unsupported = True
                logger.warning("agent_decision_shadow_logs extended columns (016) missing; falling back to 012 columns")
                with self._make_client() as client:
                    resp = client.post(
                        f"{self.supabase_url}/rest/v1/agent_decision_shadow_logs",
                        headers=self._headers(),
                        json=base_payload,
                    )
                    resp.raise_for_status()
                return TableWriteResult(
                    True, False, "agent_decision_shadow_logs", message_id, base_payload, "inserted_base_012"
                )
            raise
