"""Local JSONL shadow decision logger for SquadChat Agent Service.

Safety guarantees:
- Writes to a gitignored JSONL path (default: shadow_logs/decisions.jsonl).
- Stores SHA-256 hash of message text by default (never plaintext chat logs).
- Stores raw message text ONLY when include_text=True or SHADOW_LOG_INCLUDE_TEXT=true.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def hash_message_text(text: str | None) -> str:
    """Return SHA-256 hex digest of message text without retaining plaintext."""
    normalized = (text or "").strip().encode("utf-8")
    return hashlib.sha256(normalized).hexdigest()


class ShadowLogger:
    """Appends one JSONL record per orchestrator decision for offline calibration & audit."""

    def __init__(
        self,
        *,
        log_path: Path | str | None = None,
        include_text: bool | None = None,
    ) -> None:
        raw_path = log_path or os.getenv("SHADOW_LOG_PATH", "shadow_logs/decisions.jsonl")
        self.log_path = Path(raw_path)
        self.include_text = (
            _env_bool("SHADOW_LOG_INCLUDE_TEXT", False)
            if include_text is None
            else bool(include_text)
        )

    def build_entry(
        self,
        *,
        message_id: str,
        squad_id: str,
        message_text: str | None,
        intent: str | None,
        scores: Mapping[str, Any],
        chosen_mode: str,
        agent: str | None,
        reason: str,
        latency_ms: float,
        timestamp: str | None = None,
    ) -> dict[str, Any]:
        ts = timestamp or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        entry: dict[str, Any] = {
            "message_id": message_id,
            "squad_id": squad_id,
            "text_hash": hash_message_text(message_text),
            "intent": intent or "unknown",
            "scores": dict(scores),
            "chosen_mode": chosen_mode,
            "agent": agent,
            "reason": reason,
            "latency_ms": round(float(latency_ms), 3),
            "timestamp": ts,
        }
        if self.include_text:
            entry["text"] = message_text or ""
        return entry

    def log_decision(
        self,
        *,
        message_id: str,
        squad_id: str,
        message_text: str | None,
        intent: str | None,
        scores: Mapping[str, Any],
        chosen_mode: str,
        agent: str | None,
        reason: str,
        latency_ms: float,
        timestamp: str | None = None,
    ) -> dict[str, Any]:
        entry = self.build_entry(
            message_id=message_id,
            squad_id=squad_id,
            message_text=message_text,
            intent=intent,
            scores=scores,
            chosen_mode=chosen_mode,
            agent=agent,
            reason=reason,
            latency_ms=latency_ms,
            timestamp=timestamp,
        )
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry
