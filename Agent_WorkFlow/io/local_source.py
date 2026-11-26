"""Local scenario replay source reading scripted JSON fixtures without network access."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agents.base import load_agent_profile
from squad_loader import load_io

MessageSource = load_io("source").MessageSource

DEFAULT_AGENT_FILES = ("tech_lead.json", "qa.json", "product.json")


def default_agent_configs() -> list[dict[str, Any]]:
    return [load_agent_profile(name) for name in DEFAULT_AGENT_FILES]


def default_settings() -> dict[str, Any]:
    return {
        "silence_by_default": True,
        "max_agent_depth": 1,
        "wait_before_speaking_sec": 6.0,
        "allow_member_agent_invoking": True,
        "max_replies_per_turn": 1,
        "language_hint": "hinglish",
    }


class LocalScenarioSource(MessageSource):
    """Replays scripted local JSON scenario files into decision_input payloads."""

    def __init__(self, paths: list[Path] | Path) -> None:
        if isinstance(paths, Path):
            self.paths = [paths]
        else:
            self.paths = list(paths)

    @classmethod
    def from_directory(cls, directory: Path) -> LocalScenarioSource:
        files = sorted(
            p for p in directory.glob("*.json") if p.name != "calibration.json"
        )
        return cls(files)

    def fetch_turns(self) -> list[dict[str, Any]]:
        turns: list[dict[str, Any]] = []
        for path in self.paths:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if "cases" in raw and isinstance(raw["cases"], list):
                for item in raw["cases"]:
                    turns.append(self._normalize_turn(item))
            elif isinstance(raw, list):
                for item in raw:
                    turns.append(self._normalize_turn(item))
            else:
                turns.append(self._normalize_turn(raw))
        return turns

    def _normalize_turn(self, raw: dict[str, Any]) -> dict[str, Any]:
        if all(k in raw for k in ("squad_id", "message", "recent", "agents", "settings")):
            return raw

        squad_id = str(raw.get("squad_id") or "local-squad-1")
        msg = dict(raw["message"])
        msg.setdefault("squad_id", squad_id)
        msg.setdefault("is_agent", False)
        msg.setdefault("created_at", "2026-11-26T00:00:00Z")

        return {
            "squad_id": squad_id,
            "message": msg,
            "recent": list(raw.get("recent", [])),
            "agents": list(raw.get("agents") or default_agent_configs()),
            "settings": dict(raw.get("settings") or default_settings()),
        }
