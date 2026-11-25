"""Threshold calibration runner for SquadChat Agent Service.

Evaluates tests/scenarios/calibration.json against the intent embedding matcher
without modifying any configured thresholds, and prints:
- Per-intent accuracy (raw and post-threshold)
- Confusion matrix
- Silenced count, false-speak count, and correct-but-silenced count
- Score and gap distributions for correct vs. incorrect predictions and none/noise cases
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from orchestrator.config import get_thresholds
from orchestrator.embeddings import get_embedder, match_intent

DEFAULT_CALIBRATION_PATH = BASE_DIR / "tests" / "scenarios" / "calibration.json"


def _percentiles(values: list[float]) -> dict[str, float]:
    if not values:
        return {}
    arr = np.asarray(values, dtype=np.float64)
    return {
        "n": int(arr.size),
        "min": float(np.min(arr)),
        "p10": float(np.percentile(arr, 10)),
        "p25": float(np.percentile(arr, 25)),
        "p50": float(np.percentile(arr, 50)),
        "p75": float(np.percentile(arr, 75)),
        "p90": float(np.percentile(arr, 90)),
        "max": float(np.max(arr)),
    }


def run_calibration(
    calibration_path: Path = DEFAULT_CALIBRATION_PATH,
    *,
    backend: str = "auto",
) -> dict[str, Any]:
    data = json.loads(calibration_path.read_text(encoding="utf-8"))
    cases = data["cases"]
    thresholds = get_thresholds()
    embedder = get_embedder(backend=backend, thresholds=thresholds)

    labels = ["blocker", "open_question", "followup", "status_update", "joke", "sarcasm", "casual", "none"]
    confusion_raw: dict[str, Counter[str]] = defaultdict(Counter)
    confusion_effective: dict[str, Counter[str]] = defaultdict(Counter)

    per_intent_stats: dict[str, dict[str, int]] = {
        lbl: {
            "total": 0,
            "raw_correct": 0,
            "effective_correct": 0,
            "silenced": 0,
            "false_speak": 0,
            "correct_but_silenced": 0,
        }
        for lbl in labels
    }

    scores_correct_raw: list[float] = []
    gaps_correct_raw: list[float] = []
    scores_incorrect_raw: list[float] = []
    gaps_incorrect_raw: list[float] = []
    scores_none: list[float] = []
    gaps_none: list[float] = []

    false_speaks: list[dict[str, Any]] = []
    correct_silenced_cases: list[dict[str, Any]] = []
    total_silenced = 0

    for case in cases:
        expected = case["expected"]
        text = case["text"]
        res = match_intent(text, embedder=embedder, thresholds=thresholds)

        predicted_effective = res.top_intent if res.top_intent is not None else "none"
        raw_pred = res.raw_top_intent

        confusion_raw[expected][raw_pred] += 1
        confusion_effective[expected][predicted_effective] += 1

        st = per_intent_stats[expected]
        st["total"] += 1
        if res.silenced:
            st["silenced"] += 1
            total_silenced += 1

        if expected == "none":
            scores_none.append(res.score)
            gaps_none.append(res.gap)
            if not res.silenced:
                st["false_speak"] += 1
                false_speaks.append(
                    {
                        "id": case["id"],
                        "expected": expected,
                        "predicted": predicted_effective,
                        "score": res.score,
                        "gap": res.gap,
                        "text": text,
                    }
                )
            else:
                st["effective_correct"] += 1
        else:
            if raw_pred == expected:
                st["raw_correct"] += 1
                scores_correct_raw.append(res.score)
                gaps_correct_raw.append(res.gap)
                if res.silenced:
                    st["correct_but_silenced"] += 1
                    correct_silenced_cases.append(
                        {
                            "id": case["id"],
                            "expected": expected,
                            "score": res.score,
                            "second": res.second_intent,
                            "second_score": res.second_score,
                            "gap": res.gap,
                            "reason": res.silence_reason,
                            "text": text,
                        }
                    )
                else:
                    st["effective_correct"] += 1
            else:
                scores_incorrect_raw.append(res.score)
                gaps_incorrect_raw.append(res.gap)
                if not res.silenced:
                    st["false_speak"] += 1
                    false_speaks.append(
                        {
                            "id": case["id"],
                            "expected": expected,
                            "predicted": predicted_effective,
                            "score": res.score,
                            "gap": res.gap,
                            "text": text,
                        }
                    )

    return {
        "backend": embedder.backend_name,
        "is_fake": embedder.is_fake,
        "total_cases": len(cases),
        "thresholds": {
            "intent_min_score": thresholds.fake_intent_min_score if embedder.is_fake else thresholds.intent_min_score,
            "intent_min_gap": thresholds.fake_intent_min_gap if embedder.is_fake else thresholds.intent_min_gap,
        },
        "total_silenced": total_silenced,
        "total_false_speak": sum(s["false_speak"] for s in per_intent_stats.values()),
        "total_correct_but_silenced": sum(s["correct_but_silenced"] for s in per_intent_stats.values()),
        "per_intent": per_intent_stats,
        "confusion_effective": {k: dict(v) for k, v in confusion_effective.items()},
        "confusion_raw": {k: dict(v) for k, v in confusion_raw.items()},
        "distributions": {
            "correct_raw_score": _percentiles(scores_correct_raw),
            "correct_raw_gap": _percentiles(gaps_correct_raw),
            "incorrect_raw_score": _percentiles(scores_incorrect_raw),
            "incorrect_raw_gap": _percentiles(gaps_incorrect_raw),
            "none_score": _percentiles(scores_none),
            "none_gap": _percentiles(gaps_none),
        },
        "false_speaks": false_speaks,
        "correct_but_silenced": correct_silenced_cases,
    }


def _print_dist(name: str, dist: dict[str, float]) -> None:
    if not dist:
        print(f"  {name}: (empty, n=0)")
        return
    print(
        f"  {name:22s} n={dist['n']:2d} | min={dist['min']:.4f} p10={dist['p10']:.4f} "
        f"p25={dist['p25']:.4f} p50={dist['p50']:.4f} p75={dist['p75']:.4f} "
        f"p90={dist['p90']:.4f} max={dist['max']:.4f}"
    )


def print_report(summary: dict[str, Any]) -> None:
    print(f"=== Calibration Report (backend={summary['backend']}, is_fake={summary['is_fake']}) ===")
    print(
        f"Cases: {summary['total_cases']} | Thresholds: min_score={summary['thresholds']['intent_min_score']} "
        f"min_gap={summary['thresholds']['intent_min_gap']}"
    )
    print(
        f"Silenced total: {summary['total_silenced']} | "
        f"False-speak (wrong intent & NOT silenced): {summary['total_false_speak']} | "
        f"Correct-but-silenced (raw intent right, suppressed by threshold): {summary['total_correct_but_silenced']}"
    )

    print("\n--- Per-Intent Breakdown ---")
    header = (
        f"{'Intent':14s} | {'N':>2s} | {'RawAcc':>7s} | {'EffAcc':>7s} | "
        f"{'Silenced':>8s} | {'FalseSpk':>8s} | {'CorrSil':>7s}"
    )
    print(header)
    print("-" * len(header))
    for lbl, st in summary["per_intent"].items():
        n = st["total"]
        raw_acc = f"{(st['raw_correct'] / n) * 100:5.1f}%" if lbl != "none" else "   n/a"
        eff_acc = f"{(st['effective_correct'] / n) * 100:5.1f}%" if n else "  0.0%"
        print(
            f"{lbl:14s} | {n:2d} | {raw_acc:>7s} | {eff_acc:>7s} | "
            f"{st['silenced']:8d} | {st['false_speak']:8d} | {st['correct_but_silenced']:7d}"
        )

    all_cols = ["blocker", "open_question", "followup", "status_update", "joke", "sarcasm", "casual", "none"]
    short_cols = ["blk", "oq", "fu", "stat", "joke", "sarc", "cas", "none"]
    print("\n--- Confusion Matrix (Effective Prediction: rows=expected, cols=predicted) ---")
    print(f"{'Expected':14s} | " + " ".join(f"{c:>5s}" for c in short_cols))
    print("-" * 68)
    for row_lbl in all_cols:
        row_counts = summary["confusion_effective"].get(row_lbl, {})
        vals = " ".join(f"{row_counts.get(col, 0):5d}" for col in all_cols)
        print(f"{row_lbl:14s} | {vals}")

    print("\n--- Score & Gap Distributions ---")
    d = summary["distributions"]
    _print_dist("correct_raw_score", d["correct_raw_score"])
    _print_dist("incorrect_raw_score", d["incorrect_raw_score"])
    _print_dist("none_noise_score", d["none_score"])
    _print_dist("correct_raw_gap", d["correct_raw_gap"])
    _print_dist("incorrect_raw_gap", d["incorrect_raw_gap"])
    _print_dist("none_noise_gap", d["none_gap"])

    print(f"\n--- False-Speak Cases ({len(summary['false_speaks'])}) ---")
    for fs in summary["false_speaks"]:
        print(
            f"  [{fs['id']}] exp={fs['expected']} pred={fs['predicted']} "
            f"score={fs['score']:.4f} gap={fs['gap']:.4f} | {fs['text']}"
        )

    print(f"\n--- Correct-But-Silenced Cases ({len(summary['correct_but_silenced'])}) ---")
    for cs in summary["correct_but_silenced"]:
        print(
            f"  [{cs['id']}] exp={cs['expected']} score={cs['score']:.4f} "
            f"2nd={cs['second']}({cs['second_score']:.4f}) gap={cs['gap']:.4f} "
            f"reason={cs['reason']} | {cs['text']}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run threshold calibration against calibration.json")
    parser.add_argument("--file", type=Path, default=DEFAULT_CALIBRATION_PATH)
    parser.add_argument("--backend", choices=("auto", "onnx", "fake"), default="auto")
    args = parser.parse_args()
    summary = run_calibration(args.file, backend=args.backend)
    print_report(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
