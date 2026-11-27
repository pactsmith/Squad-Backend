"""Threshold calibration runner for SquadChat Agent Service.

Evaluates tests/scenarios/calibration.json with:
1. Collapsed 'no_action' intent (joke + sarcasm + casual merged at match time)
2. Rules + embeddings cascade coverage (how many cases rules.py catches before embeddings)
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
from orchestrator.embeddings import INTENT_COLLAPSE_MAP, get_embedder, match_intent
from orchestrator.rules import evaluate_rules

DEFAULT_CALIBRATION_PATH = BASE_DIR / "tests" / "scenarios" / "calibration.json"
DEFAULT_EVALUATION_PATH = BASE_DIR / "tests" / "scenarios" / "evaluation_dataset.json"
DEFAULT_AGENTS = [
    {"id": "tech-lead", "name": "Tech Lead", "enabled": True},
    {"id": "qa-agent", "name": "QA Agent", "enabled": True},
    {"id": "product-mgr", "name": "Product Manager", "enabled": True},
]

SILENT_EXPECTED_LABELS = frozenset({
    "none",
    "no_action",
    "joke",
    "sarcasm",
    "casual",
    "status_update",
    "h2h_silence",
    "unsupported_agent",
    "unknown_handle",
})

SILENT_PREDICTED_LABELS = frozenset({
    "none",
    "no_action",
    "status_update",
    "silence",
})

ACTIONABLE_PREDICTED_LABELS = frozenset({
    "blocker",
    "open_question",
    "followup",
    "mention",
    "speak",
})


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


def _collapse_expected(label: str) -> str:
    return INTENT_COLLAPSE_MAP.get(label, label)


def run_calibration(
    calibration_path: Path = DEFAULT_CALIBRATION_PATH,
    *,
    backend: str = "auto",
) -> dict[str, Any]:
    data = json.loads(calibration_path.read_text(encoding="utf-8"))
    cases = data["cases"]
    thresholds = get_thresholds()
    embedder = get_embedder(backend=backend, thresholds=thresholds)

    labels = sorted({_collapse_expected(c["expected"]) for c in cases} | {"none", "no_action"})
    confusion_embed: dict[str, Counter[str]] = defaultdict(Counter)
    confusion_cascade: dict[str, Counter[str]] = defaultdict(Counter)

    per_intent_stats: dict[str, dict[str, int]] = {
        lbl: {
            "total": 0,
            "raw_correct": 0,
            "effective_correct": 0,
            "cascade_correct": 0,
            "silenced": 0,
            "false_speak": 0,
            "correct_but_silenced": 0,
            "rules_caught": 0,
            "cascade_false_speak": 0,
        }
        for lbl in labels
    }

    scores_correct_raw: list[float] = []
    gaps_correct_raw: list[float] = []
    scores_incorrect_raw: list[float] = []
    gaps_incorrect_raw: list[float] = []
    scores_none: list[float] = []
    gaps_none: list[float] = []

    embed_false_speaks: list[dict[str, Any]] = []
    cascade_false_speaks: list[dict[str, Any]] = []
    rules_caught_breakdown: Counter[str] = Counter()
    total_silenced_embed = 0
    total_rules_caught = 0

    for case in cases:
        expected = _collapse_expected(case["expected"])
        text = case["text"]
        msg = {
            "id": case["id"],
            "sender_id": "u-cal",
            "sender_name": "Aarav",
            "text": text,
            "is_agent": False,
            "created_at": "2026-11-26T00:00:00Z",
        }
        rule_eval = evaluate_rules(msg, [], DEFAULT_AGENTS)
        res = match_intent(text, embedder=embedder, thresholds=thresholds)

        predicted_embed = res.top_intent if res.top_intent is not None else "none"
        raw_pred = res.raw_top_intent

        confusion_embed[expected][predicted_embed] += 1
        st = per_intent_stats[expected]
        st["total"] += 1
        if res.silenced:
            st["silenced"] += 1
            total_silenced_embed += 1

        # Cascade prediction (rules -> embeddings)
        if rule_eval.recommended_action != "pass_to_embeddings":
            st["rules_caught"] += 1
            total_rules_caught += 1
            if rule_eval.recommended_action == "silence":
                cascade_pred = "none"
                rules_caught_breakdown["silence:" + "+".join(rule_eval.matched_rules)] += 1
            else:
                cascade_pred = rule_eval.rule_intent or predicted_embed
                rules_caught_breakdown["speak:" + (rule_eval.rule_intent or "mention")] += 1
        else:
            cascade_pred = predicted_embed
        confusion_cascade[expected][cascade_pred] += 1

        is_silent_exp = expected in SILENT_EXPECTED_LABELS
        is_silent_pred = cascade_pred in SILENT_PREDICTED_LABELS

        if is_silent_exp:
            if not is_silent_pred:
                st["cascade_false_speak"] += 1
                cascade_false_speaks.append(
                    {
                        "id": case["id"],
                        "expected": expected,
                        "predicted": cascade_pred,
                        "via": rule_eval.recommended_action if rule_eval.recommended_action != "pass_to_embeddings" else "embeddings",
                        "matched_rules": rule_eval.matched_rules,
                        "text": text,
                    }
                )
            else:
                st["cascade_correct"] += 1
        else:
            # Actionable expected
            if is_silent_pred:
                pass
            elif cascade_pred == expected or (expected == "mention" and cascade_pred in ACTIONABLE_PREDICTED_LABELS):
                st["cascade_correct"] += 1
            else:
                st["cascade_false_speak"] += 1
                cascade_false_speaks.append(
                    {
                        "id": case["id"],
                        "expected": expected,
                        "predicted": cascade_pred,
                        "via": rule_eval.recommended_action if rule_eval.recommended_action != "pass_to_embeddings" else "embeddings",
                        "matched_rules": rule_eval.matched_rules,
                        "text": text,
                    }
                )

        if is_silent_exp:
            scores_none.append(res.score)
            gaps_none.append(res.gap)
            if predicted_embed in SILENT_PREDICTED_LABELS:
                st["effective_correct"] += 1
            else:
                st["false_speak"] += 1
                embed_false_speaks.append(
                    {
                        "id": case["id"],
                        "expected": expected,
                        "predicted": predicted_embed,
                        "score": res.score,
                        "gap": res.gap,
                        "text": text,
                    }
                )
        else:
            if raw_pred == expected:
                st["raw_correct"] += 1
                scores_correct_raw.append(res.score)
                gaps_correct_raw.append(res.gap)
                if res.silenced:
                    st["correct_but_silenced"] += 1
                else:
                    st["effective_correct"] += 1
            else:
                scores_incorrect_raw.append(res.score)
                gaps_incorrect_raw.append(res.gap)
                if not res.silenced and predicted_embed not in SILENT_PREDICTED_LABELS:
                    st["false_speak"] += 1
                    embed_false_speaks.append(
                        {
                            "id": case["id"],
                            "expected": expected,
                            "predicted": predicted_embed,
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
        "total_silenced_embed": total_silenced_embed,
        "total_false_speak_embed": sum(s["false_speak"] for s in per_intent_stats.values()),
        "total_correct_but_silenced": sum(s["correct_but_silenced"] for s in per_intent_stats.values()),
        "total_rules_caught": total_rules_caught,
        "total_false_speak_cascade": sum(s["cascade_false_speak"] for s in per_intent_stats.values()),
        "rules_caught_breakdown": dict(rules_caught_breakdown),
        "per_intent": per_intent_stats,
        "confusion_embed": {k: dict(v) for k, v in confusion_embed.items()},
        "confusion_cascade": {k: dict(v) for k, v in confusion_cascade.items()},
        "distributions": {
            "correct_raw_score": _percentiles(scores_correct_raw),
            "correct_raw_gap": _percentiles(gaps_correct_raw),
            "incorrect_raw_score": _percentiles(scores_incorrect_raw),
            "incorrect_raw_gap": _percentiles(gaps_incorrect_raw),
            "none_score": _percentiles(scores_none),
            "none_gap": _percentiles(gaps_none),
        },
        "embed_false_speaks": embed_false_speaks,
        "cascade_false_speaks": cascade_false_speaks,
    }


def _print_matrix(title: str, matrix: dict[str, dict[str, int]]) -> None:
    all_cols = ["blocker", "open_question", "followup", "status_update", "no_action", "none"]
    short_cols = ["blk", "oq", "fu", "stat", "no_act", "none"]
    print(f"\n--- {title} (rows=expected, cols=predicted) ---")
    print(f"{'Expected':14s} | " + " ".join(f"{c:>6s}" for c in short_cols))
    print("-" * 62)
    for row_lbl in all_cols:
        row_counts = matrix.get(row_lbl, {})
        vals = " ".join(f"{row_counts.get(col, 0):6d}" for col in all_cols)
        print(f"{row_lbl:14s} | {vals}")


def print_report(summary: dict[str, Any]) -> None:
    print(f"=== Calibration Report (collapsed no_action, backend={summary['backend']}) ===")
    print(
        f"Cases: {summary['total_cases']} | Thresholds: min_score={summary['thresholds']['intent_min_score']} "
        f"min_gap={summary['thresholds']['intent_min_gap']}"
    )
    print(
        f"Embeddings-only -> Silenced: {summary['total_silenced_embed']} | "
        f"False-speak: {summary['total_false_speak_embed']} | "
        f"Correct-but-silenced: {summary['total_correct_but_silenced']}"
    )
    print(
        f"Rules + Embeddings Cascade -> Rules caught before embeddings: {summary['total_rules_caught']}/{summary['total_cases']} | "
        f"Cascade False-speak: {summary['total_false_speak_cascade']}"
    )

    print("\n--- Per-Intent Breakdown ---")
    header = (
        f"{'Intent':16s} | {'N':>2s} | {'RawAcc':>7s} | {'EmbEff':>7s} | {'CasAcc':>7s} | "
        f"{'RuleHit':>7s} | {'EmbFSpk':>7s} | {'CasFSpk':>7s} | {'CorrSil':>7s}"
    )
    print(header)
    print("-" * len(header))
    for lbl, st in summary["per_intent"].items():
        n = st["total"]
        is_silent = lbl in SILENT_EXPECTED_LABELS
        raw_acc = f"{(st['raw_correct'] / n) * 100:5.1f}%" if not is_silent else "   n/a"
        eff_acc = f"{(st['effective_correct'] / n) * 100:5.1f}%" if n else "  0.0%"
        cas_acc = f"{(st['cascade_correct'] / n) * 100:5.1f}%" if n else "  0.0%"
        print(
            f"{lbl:16s} | {n:2d} | {raw_acc:>7s} | {eff_acc:>7s} | {cas_acc:>7s} | "
            f"{st['rules_caught']:7d} | {st['false_speak']:7d} | {st['cascade_false_speak']:7d} | {st['correct_but_silenced']:7d}"
        )

    _print_matrix("Embeddings-Only Confusion Matrix", summary["confusion_embed"])
    _print_matrix("Rules + Embeddings Cascade Confusion Matrix", summary["confusion_cascade"])

    print("\n--- Rules Caught Before Embeddings Breakdown ---")
    for k, v in sorted(summary["rules_caught_breakdown"].items()):
        print(f"  {k}: {v}")

    print(f"\n--- Cascade False-Speak Cases ({len(summary['cascade_false_speaks'])}) ---")
    for fs in summary["cascade_false_speaks"]:
        print(
            f"  [{fs['id']}] exp={fs['expected']} pred={fs['predicted']} via={fs['via']} "
            f"rules={fs['matched_rules']} | {fs['text']}"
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
