"""Local scenario replay source reading scripted JSON fixtures without network access."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agents.base import load_agent_profile
from squad_loader import load_io

MessageSource = load_io("source").MessageSource

DEFAULT_AGENT_FILES = ("tech_lead.json", "qa.json", "product.json")


@dataclass(frozen=True)
class ScenarioTurnRecord:
    """Flattened turn from a scenario file with preserved scenario id and expectations."""

    scenario_id: str
    category: str
    turn_index: int
    turn: dict[str, Any]
    expected: dict[str, Any] | None = None
    wait_newer_messages: list[dict[str, Any]] | None = None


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

    def fetch_turn_records(self) -> list[ScenarioTurnRecord]:
        """Flatten scenarios[].turns[], cases[], list[], or single turns with metadata."""
        records: list[ScenarioTurnRecord] = []
        for path in self.paths:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("scenarios"), list):
                for sc in raw["scenarios"]:
                    sc_id = str(sc.get("id") or path.stem)
                    category = str(sc.get("category") or "scenario")
                    turns_list = sc.get("turns") or []
                    exp_per_turn = sc.get("expected_per_turn")
                    default_exp = sc.get("expected")
                    for idx, item in enumerate(turns_list):
                        exp = (
                            exp_per_turn[idx]
                            if isinstance(exp_per_turn, list) and idx < len(exp_per_turn)
                            else default_exp
                        )
                        norm_turn = self._normalize_turn(item, trace_id=f"{sc_id}#t{idx + 1}")
                        wait_msgs = item.get("wait_newer_messages")
                        records.append(
                            ScenarioTurnRecord(
                                scenario_id=sc_id,
                                category=category,
                                turn_index=idx,
                                turn=norm_turn,
                                expected=exp,
                                wait_newer_messages=list(wait_msgs) if isinstance(wait_msgs, list) else None,
                            )
                        )
            elif isinstance(raw, dict) and isinstance(raw.get("cases"), list):
                for idx, item in enumerate(raw["cases"]):
                    sc_id = str(item.get("id") or f"{path.stem}-{idx + 1}")
                    norm_turn = self._normalize_turn(item, trace_id=sc_id)
                    records.append(
                        ScenarioTurnRecord(
                            scenario_id=sc_id,
                            category=str(item.get("category") or "case"),
                            turn_index=0,
                            turn=norm_turn,
                            expected=item.get("expected") if isinstance(item.get("expected"), dict) else None,
                        )
                    )
            elif isinstance(raw, list):
                for idx, item in enumerate(raw):
                    sc_id = str(item.get("id") or f"{path.stem}-{idx + 1}")
                    records.append(
                        ScenarioTurnRecord(
                            scenario_id=sc_id,
                            category=str(item.get("category") or "item"),
                            turn_index=0,
                            turn=self._normalize_turn(item, trace_id=sc_id),
                            expected=item.get("expected") if isinstance(item.get("expected"), dict) else None,
                        )
                    )
            else:
                sc_id = str(raw.get("id") or raw.get("trace_id") or path.stem)
                records.append(
                    ScenarioTurnRecord(
                        scenario_id=sc_id,
                        category=str(raw.get("category") or "single"),
                        turn_index=0,
                        turn=self._normalize_turn(raw, trace_id=sc_id),
                        expected=raw.get("expected") if isinstance(raw.get("expected"), dict) else None,
                    )
                )
        return records

    def fetch_turns(self) -> list[dict[str, Any]]:
        return [rec.turn for rec in self.fetch_turn_records()]

    def _normalize_turn(self, raw: dict[str, Any], *, trace_id: str | None = None) -> dict[str, Any]:
        if all(k in raw for k in ("squad_id", "message", "recent", "agents", "settings")):
            turn = {
                "squad_id": raw["squad_id"],
                "message": raw["message"],
                "recent": raw["recent"],
                "agents": raw["agents"],
                "settings": raw["settings"],
            }
            if raw.get("trace_id") or trace_id:
                turn["trace_id"] = str(raw.get("trace_id") or trace_id)
            if raw.get("timestamp"):
                turn["timestamp"] = raw["timestamp"]
            return turn

        squad_id = str(raw.get("squad_id") or "local-squad-1")
        msg = dict(raw["message"])
        msg.setdefault("squad_id", squad_id)
        msg.setdefault("is_agent", False)
        msg.setdefault("created_at", "2026-11-26T00:00:00Z")

        turn: dict[str, Any] = {
            "squad_id": squad_id,
            "message": msg,
            "recent": list(raw.get("recent", [])),
            "agents": list(raw.get("agents") or default_agent_configs()),
            "settings": dict(raw.get("settings") or default_settings()),
        }
        if raw.get("trace_id") or trace_id:
            turn["trace_id"] = str(raw.get("trace_id") or trace_id)
        return turn
