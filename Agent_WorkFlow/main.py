"""Entrypoint and turn-evaluation pipeline for the SquadChat Agent Service."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

from contracts.validator import validate_decision_input, validate_decision_output


def evaluate_turn(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate input, run the turn pipeline (no-op silence until Step 2+), and validate output."""
    started = time.perf_counter()
    validate_decision_input(payload)

    decisions = [
        {
            "agent": agent["id"],
            "mode": "none",
            "reason": "No-op orchestrator stub (silence by default until Steps 2-4 land).",
            "confidence": 0.0,
            "urgency": "low",
            "is_lead": False,
            "wait_sec": float(payload["settings"].get("wait_before_speaking_sec", 0.0)),
            "intent": "unknown",
            "rule_hit": None,
        }
        for agent in payload.get("agents", [])
        if agent.get("enabled", True)
    ]

    output: dict[str, Any] = {
        "squad_id": payload["squad_id"],
        "message_id": payload["message"]["id"],
        "decisions": decisions,
        "replies": [],
        "silenced": True,
        "latency_ms": round((time.perf_counter() - started) * 1000.0, 3),
    }
    if "trace_id" in payload:
        output["trace_id"] = payload["trace_id"]

    validate_decision_output(output)
    return output


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    root = Path(__file__).resolve().parent
    if args and args[0] == "--eval-json":
        raw = json.load(sys.stdin)
        result = evaluate_turn(raw)
        print(json.dumps(result))
        return 0
    print(f"SquadChat Agent Service initialized at {root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
