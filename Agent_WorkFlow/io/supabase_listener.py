"""Mock-tested Supabase listener reading public.messages matching migrations 002, 009, 011."""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

import httpx

from orchestrator.config import get_thresholds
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


def parse_squad_ids(raw: str | Sequence[str] | None) -> tuple[str, ...]:
    """Parse a comma-separated string or sequence of squad IDs into a deduplicated tuple."""
    if raw is None:
        return ()
    items: list[str] = []
    if isinstance(raw, str):
        candidates = raw.split(",")
    else:
        candidates = [str(item) for item in raw]
    for item in candidates:
        cleaned = item.strip()
        if cleaned and cleaned not in items:
            items.append(cleaned)
    return tuple(items)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def is_missing_relation_error(exc: httpx.HTTPStatusError) -> bool:
    """Return True when PostgREST reports that a requested table does not exist yet."""
    resp = exc.response
    if resp is None or resp.status_code not in (400, 404):
        return False
    body = (resp.text or "").lower()
    return (
        "pgrst205" in body
        or "42p01" in body
        or "does not exist" in body
        or "could not find the table" in body
    )


def apply_squad_agent_settings(
    base_agents: Sequence[Mapping[str, Any]],
    settings_rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Apply squad_agent_settings rows onto default agent profile configs."""
    by_agent = {str(r["agent_id"]): r for r in settings_rows if r.get("agent_id")}
    resolved: list[dict[str, Any]] = []
    for agent in base_agents:
        cfg = dict(agent)
        row = by_agent.get(str(cfg.get("id", "")))
        if row is not None:
            chattiness = str(row.get("chattiness") or "balanced").strip().lower()
            enabled = bool(row.get("enabled", True))
            if not enabled or chattiness == "silent":
                cfg["enabled"] = False
            else:
                cfg["enabled"] = True
                if chattiness == "proactive":
                    cfg["min_confidence"] = round(max(0.50, float(cfg.get("min_confidence", 0.65)) - 0.08), 4)
                    cfg["wait_before_speaking_sec"] = min(float(cfg.get("wait_before_speaking_sec", 6.0)), 3.0)
                if row.get("wait_before_speaking_sec") is not None:
                    cfg["wait_before_speaking_sec"] = float(row["wait_before_speaking_sec"])
                if row.get("max_msgs_per_10min") is not None:
                    cfg["max_msgs_per_10min"] = int(row["max_msgs_per_10min"])
                if row.get("cooldown_sec") is not None:
                    cfg["cooldown_sec"] = float(row["cooldown_sec"])
        resolved.append(cfg)
    return resolved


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

    _SELECT_COLS = (
        "id,squad_id,sender_id,sender_name,role_title,text,type,"
        "is_agent,agent_id,agent_type,reactions,reply_to,created_at"
    )

    def __init__(
        self,
        *,
        squad_id: str | None = None,
        squad_ids: Sequence[str] | str | None = None,
        supabase_url: str | None = None,
        service_key: str | None = None,
        agents: Sequence[dict[str, Any]] | None = None,
        settings: Mapping[str, Any] | None = None,
        poll_interval_sec: float | None = None,
        recent_history_limit: int | None = None,
        start_from_now: bool = False,
        fetch_recent_from_db: bool = False,
        load_settings_from_db: bool = False,
        timeout_sec: float = 10.0,
        http_transport: httpx.BaseTransport | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if squad_ids is not None:
            parsed_ids = parse_squad_ids(squad_ids)
        elif squad_id is not None:
            parsed_ids = parse_squad_ids(squad_id)
        else:
            parsed_ids = parse_squad_ids(os.getenv("SQUAD_IDS", ""))

        self.squad_ids: tuple[str, ...] = parsed_ids
        self.squad_id: str | None = parsed_ids[0] if len(parsed_ids) == 1 else squad_id
        self.supabase_url = (supabase_url if supabase_url is not None else os.getenv("SUPABASE_URL", "")).rstrip("/")
        self.service_key = service_key if service_key is not None else os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
        self.agents = list(agents) if agents is not None else default_agent_configs()
        self.settings = dict(settings) if settings is not None else default_settings()
        self.poll_interval_sec = (
            float(poll_interval_sec)
            if poll_interval_sec is not None
            else float(os.getenv("POLL_INTERVAL_SEC", "2.0"))
        )
        thresholds = get_thresholds()
        self.recent_history_limit = (
            max(0, int(recent_history_limit))
            if recent_history_limit is not None
            else thresholds.recent_history_limit
        )
        self.fetch_recent_from_db = bool(fetch_recent_from_db)
        self.load_settings_from_db = bool(load_settings_from_db)
        self._settings_table_missing = False
        self._settings_missing_logged = False
        self.timeout_sec = timeout_sec
        self._transport = http_transport
        self._sleep = sleep_fn
        self.last_seen_created_at: str | None = _utc_now_iso() if start_from_now else None

    def _validate_config(self) -> None:
        if _is_placeholder(self.supabase_url) or _is_placeholder(self.service_key):
            raise RuntimeError(
                "SupabaseListener requires non-placeholder SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY from env"
            )

    def _auth_headers(self) -> dict[str, str]:
        return {
            "apikey": self.service_key,
            "Authorization": f"Bearer {self.service_key}",
        }

    def _http_get(self, path: str, params: Mapping[str, str]) -> list[dict[str, Any]]:
        self._validate_config()
        client_kwargs: dict[str, Any] = {"timeout": httpx.Timeout(self.timeout_sec)}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        with httpx.Client(**client_kwargs) as client:
            resp = client.get(f"{self.supabase_url}/rest/v1/{path}", params=dict(params), headers=self._auth_headers())
            resp.raise_for_status()
            data = resp.json()
            return list(data) if isinstance(data, list) else []

    def _with_backoff(self, fn: Callable[[], Any], *, max_retries: int = 3, base_sec: float = 1.0) -> Any:
        last_exc: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                return fn()
            except (httpx.HTTPError, httpx.TimeoutException) as exc:
                last_exc = exc
                if attempt >= max_retries:
                    break
                delay = compute_backoff_delay(attempt, base_sec=base_sec)
                logger.warning(
                    "supabase_listener retry attempt=%d delay_sec=%.1f err=%s",
                    attempt + 1,
                    delay,
                    type(exc).__name__,
                )
                self._sleep(delay)
        assert last_exc is not None
        raise last_exc

    def fetch_recent_messages(
        self,
        squad_id: str,
        *,
        before_or_at_created_at: str | None = None,
        exclude_message_id: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch last N messages for a squad in ascending chronological order for context."""
        target_limit = self.recent_history_limit if limit is None else max(0, int(limit))
        if target_limit <= 0:
            return []

        params: dict[str, str] = {
            "select": self._SELECT_COLS,
            "squad_id": f"eq.{squad_id}",
            "order": "created_at.desc",
            "limit": str(target_limit + 5),
        }
        if before_or_at_created_at:
            params["created_at"] = f"lte.{before_or_at_created_at}"

        rows = self._http_get("messages", params)
        normalized = [normalize_supabase_message_row(r) for r in rows]
        if exclude_message_id:
            normalized = [m for m in normalized if m["id"] != exclude_message_id]
        normalized.reverse()
        return normalized[-target_limit:]

    def fetch_squad_agent_settings(self, squad_id: str) -> list[dict[str, Any]]:
        """Fetch per-squad agent settings; fall back cleanly (log once) if table is absent."""
        if self._settings_table_missing:
            return []
        params: dict[str, str] = {
            "select": "squad_id,agent_id,enabled,chattiness,wait_before_speaking_sec,max_msgs_per_10min,cooldown_sec",
            "squad_id": f"eq.{squad_id}",
        }
        try:
            return self._http_get("squad_agent_settings", params)
        except httpx.HTTPStatusError as exc:
            if is_missing_relation_error(exc):
                self._settings_table_missing = True
                if not self._settings_missing_logged:
                    logger.warning("squad_agent_settings table missing; falling back to default agent profiles")
                    self._settings_missing_logged = True
                return []
            raise

    def fetch_messages_after(
        self,
        squad_id: str,
        *,
        after_created_at: str,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        """Fetch newer messages in a squad created strictly after a trigger message timestamp."""
        params: dict[str, str] = {
            "select": self._SELECT_COLS,
            "squad_id": f"eq.{squad_id}",
            "created_at": f"gt.{after_created_at}",
            "order": "created_at.asc",
            "limit": str(limit),
        }
        rows = self._http_get("messages", params)
        return [normalize_supabase_message_row(r) for r in rows]

    def poll_once(self, *, limit: int = 25) -> list[dict[str, Any]]:
        params: dict[str, str] = {
            "select": self._SELECT_COLS,
            "order": "created_at.asc",
            "limit": str(limit),
        }
        if len(self.squad_ids) == 1:
            params["squad_id"] = f"eq.{self.squad_ids[0]}"
        elif len(self.squad_ids) > 1:
            joined = ",".join(self.squad_ids)
            params["squad_id"] = f"in.({joined})"

        if self.last_seen_created_at:
            params["created_at"] = f"gt.{self.last_seen_created_at}"

        rows = self._http_get("messages", params)
        normalized = [normalize_supabase_message_row(r) for r in rows]
        if normalized:
            self.last_seen_created_at = normalized[-1]["created_at"]

        turns: list[dict[str, Any]] = []
        per_squad_recent_cache: dict[str, list[dict[str, Any]]] = {}
        per_squad_agents_cache: dict[str, list[dict[str, Any]]] = {}

        for idx, msg in enumerate(normalized):
            # Advance cursor past agent messages above, but never re-trigger pipeline on agent replies
            if msg.get("is_agent"):
                continue

            msg_squad_id = msg["squad_id"]
            if self.fetch_recent_from_db:
                recent = self.fetch_recent_messages(
                    msg_squad_id,
                    before_or_at_created_at=msg["created_at"],
                    exclude_message_id=msg["id"],
                )
            else:
                if msg_squad_id not in per_squad_recent_cache:
                    per_squad_recent_cache[msg_squad_id] = [
                        m for m in normalized[:idx] if m["squad_id"] == msg_squad_id
                    ]
                recent = list(per_squad_recent_cache[msg_squad_id])
                per_squad_recent_cache[msg_squad_id].append(msg)

            if self.load_settings_from_db:
                if msg_squad_id not in per_squad_agents_cache:
                    settings_rows = self.fetch_squad_agent_settings(msg_squad_id)
                    per_squad_agents_cache[msg_squad_id] = apply_squad_agent_settings(self.agents, settings_rows)
                turn_agents = [dict(a) for a in per_squad_agents_cache[msg_squad_id]]
            else:
                turn_agents = [dict(a) for a in self.agents]

            turns.append(
                {
                    "squad_id": msg_squad_id,
                    "message": msg,
                    "recent": recent,
                    "agents": turn_agents,
                    "settings": dict(self.settings),
                }
            )
        return turns

    def fetch_turns_with_backoff(self, *, max_retries: int = 3, base_sec: float = 1.0) -> list[dict[str, Any]]:
        """Fetch turns retrying transient network/5xx errors with exponential backoff."""
        return self._with_backoff(self.poll_once, max_retries=max_retries, base_sec=base_sec)

    def fetch_turns(self) -> list[dict[str, Any]]:
        return self.fetch_turns_with_backoff()
