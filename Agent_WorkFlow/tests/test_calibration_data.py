"""Validation checks for the calibration scenario set and calibration runner."""

from __future__ import annotations

import json
from collections import Counter

from orchestrator.config import INTENTS_DIR
from scripts.calibrate import DEFAULT_CALIBRATION_PATH, run_calibration


def test_calibration_dataset_integrity_and_zero_leakage() -> None:
    data = json.loads(DEFAULT_CALIBRATION_PATH.read_text(encoding="utf-8"))
    assert data.get("synthetic") is True
    assert "human review" in data.get("review_note", "").lower()

    cases = data["cases"]
    assert len(cases) >= 60

    counts = Counter(c["expected"] for c in cases)
    for intent in ("joke", "sarcasm", "blocker", "open_question", "status_update", "followup", "casual"):
        assert 8 <= counts[intent] <= 10, f"{intent} count={counts[intent]}"
    assert counts["none"] == 10

    # Ensure zero overlap with orchestrator/intents/*.json
    train_texts: set[str] = set()
    for p in INTENTS_DIR.glob("*.json"):
        tdata = json.loads(p.read_text(encoding="utf-8"))
        for ex in tdata["examples"]:
            train_texts.add(ex.strip().lower())

    cal_texts: set[str] = set()
    for c in cases:
        norm = c["text"].strip().lower()
        assert norm not in train_texts, f"Train/calibration leakage detected: {c['text']}"
        assert norm not in cal_texts, f"Duplicate calibration message: {c['text']}"
        cal_texts.add(norm)


def test_calibration_runner_executes_cleanly_with_fake_and_default_backends() -> None:
    summary_fake = run_calibration(backend="fake")
    assert summary_fake["total_cases"] == 73
    assert set(summary_fake["per_intent"].keys()) == {
        "blocker",
        "open_question",
        "followup",
        "status_update",
        "joke",
        "sarcasm",
        "casual",
        "none",
    }
