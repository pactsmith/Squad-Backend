"""Scenario suite runner for SquadChat Agent Service.

Executes all scripted Hinglish/English multi-turn scenarios offline or against the
configured LLM_PROVIDER env var, prints per-scenario PASS/FAIL, overall accuracy,
false-speak / false-silence rates, p50/p95 latency, and optional --show-replies details.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from llm.client import LLMClient
from main import AgentServicePipeline, format_turn_console_view
from orchestrator.cooldown import BoundedDedupeCache, CooldownTracker
from orchestrator.embeddings import get_embedder
from orchestrator.policy import did_human_answer_during_wait
from squad_loader import load_io

_local_source = load_io("local_source")
default_agent_configs = _local_source.default_agent_configs
default_settings = _local_source.default_settings

DEFAULT_SCENARIOS_PATH = BASE_DIR / "tests" / "scenarios" / "scenarios_v1.json"


def _normalize_turn(raw: dict[str, Any]) -> dict[str, Any]:
    squad_id = str(raw.get("squad_id") or "sq-eng")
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


def _check_expectation(out: dict[str, Any], exp: dict[str, Any]) -> tuple[bool, str]:
    silenced = bool(out.get("silenced", True))
    replies = out.get("replies", [])
    decisions = out.get("decisions", [])
    speaking = [d for d in decisions if d["mode"] != "none"]

    if silenced != exp["silenced"]:
        if exp["silenced"] and not silenced:
            return False, f"false_speak(got modes={[d['mode'] for d in speaking]}, agent={[d['agent'] for d in speaking]})"
        return False, f"false_silence(reason={decisions[0].get('reason') if decisions else 'none'})"

    if len(replies) > int(exp.get("max_replies", 1)):
        return False, f"too_many_replies({len(replies)}>{exp['max_replies']})"

    allowed_modes = set(exp.get("allowed_modes", []))
    if allowed_modes:
        actual_modes = {d["mode"] for d in speaking} if speaking else {"none"}
        if not actual_modes.issubset(allowed_modes):
            return False, f"mode_mismatch(expected={sorted(allowed_modes)}, got={sorted(actual_modes)})"

    expected_agent = exp.get("expected_agent")
    if expected_agent and not any(r["agent"] == expected_agent for r in replies):
        return False, f"wrong_agent(expected={expected_agent}, got={[r['agent'] for r in replies]})"

    return True, "ok"


def run_scenarios(
    scenarios_path: Path = DEFAULT_SCENARIOS_PATH,
    *,
    backend: str = "auto",
    warmup_and_bench_repeats: int = 10,
    llm_client: LLMClient | None = None,
) -> dict[str, Any]:
    data = json.loads(scenarios_path.read_text(encoding="utf-8"))
    scenarios = data["scenarios"]
    embedder = get_embedder(backend=backend)
    llm = llm_client or LLMClient()  # Reads LLM_PROVIDER and LLM_FALLBACK_ORDER from env (default: fake)
    active_llm_provider = llm.fallback_order[0]

    results: list[dict[str, Any]] = []
    turn_views: list[str] = []
    latencies_ms: list[float] = []
    false_speak_count = 0
    false_silence_count = 0

    for sc in scenarios:
        pipeline = AgentServicePipeline(
            embedder=embedder,
            llm_client=llm,
            dedupe_cache=BoundedDedupeCache(),
            cooldown_tracker=CooldownTracker(),
        )
        turns = sc["turns"]
        exp_list = sc.get("expected_per_turn") or [sc["expected"]] * len(turns)

        sc_passed = True
        sc_details: list[str] = []
        turn_now = 100.0

        for idx, (raw_turn, exp) in enumerate(zip(turns, exp_list)):
            payload = _normalize_turn(raw_turn)
            t0 = time.perf_counter()

            wait_msgs = raw_turn.get("wait_newer_messages")
            out = pipeline.process_turn(payload, now=turn_now)
            if (
                not out["silenced"]
                and wait_msgs is not None
                and any(float(d.get("wait_sec", 0.0)) > 0.0 for d in out["decisions"] if d["mode"] != "none")
                and did_human_answer_during_wait(payload["message"], wait_msgs)
            ):
                out = {
                    "squad_id": payload["squad_id"],
                    "message_id": payload["message"]["id"],
                    "decisions": [
                        {
                            **d,
                            "mode": "none",
                            "reason": "Human answered during wait_before_speaking window; agent reply cancelled.",
                            "is_lead": False,
                            "wait_sec": 0.0,
                            "rule_hit": "human_answered_during_wait",
                        }
                        for d in out["decisions"]
                    ],
                    "replies": [],
                    "silenced": True,
                    "latency_ms": out["latency_ms"],
                }

            elapsed = (time.perf_counter() - t0) * 1000.0
            latencies_ms.append(elapsed)
            turn_now += 1.0

            label = f"{sc['id']}#t{idx + 1}" if len(turns) > 1 else sc["id"]
            turn_views.append(
                format_turn_console_view(label, payload["message"].get("text"), out)
            )

            ok, detail = _check_expectation(out, exp)
            if not ok:
                sc_passed = False
                if detail.startswith("false_speak"):
                    false_speak_count += 1
                elif detail.startswith("false_silence"):
                    false_silence_count += 1
            sc_details.append(f"t{idx+1}:{detail}")

        results.append(
            {
                "id": sc["id"],
                "category": sc["category"],
                "passed": sc_passed,
                "details": ", ".join(sc_details),
                "text": turns[-1]["message"]["text"],
            }
        )

    # Extra repeated pass for steady-state decision latency using fake LLM to isolate orchestrator cost
    bench_llm = LLMClient(provider="fake") if active_llm_provider != "fake" else llm
    bench_latencies: list[float] = []
    if warmup_and_bench_repeats > 0:
        for _ in range(warmup_and_bench_repeats):
            for sc in scenarios:
                pipe_b = AgentServicePipeline(
                    embedder=embedder,
                    llm_client=bench_llm,
                    dedupe_cache=BoundedDedupeCache(),
                    cooldown_tracker=CooldownTracker(),
                )
                for raw_turn in sc["turns"]:
                    payload = _normalize_turn(raw_turn)
                    ts = time.perf_counter()
                    _ = pipe_b.process_turn(payload, now=100.0)
                    bench_latencies.append((time.perf_counter() - ts) * 1000.0)

    lat_arr = np.asarray(bench_latencies or latencies_ms, dtype=np.float64)
    passed_count = sum(1 for r in results if r["passed"])
    total_count = len(results)
    accuracy = (passed_count / total_count) * 100.0 if total_count else 0.0

    return {
        "backend": embedder.backend_name,
        "is_fake": embedder.is_fake,
        "llm_provider": active_llm_provider,
        "llm_fallback_order": list(llm.fallback_order),
        "total": total_count,
        "passed": passed_count,
        "failed": total_count - passed_count,
        "accuracy_pct": round(accuracy, 2),
        "false_speak_count": false_speak_count,
        "false_silence_count": false_silence_count,
        "latency_samples": int(lat_arr.size),
        "p50_ms": round(float(np.percentile(lat_arr, 50)), 3),
        "p95_ms": round(float(np.percentile(lat_arr, 95)), 3),
        "p99_ms": round(float(np.percentile(lat_arr, 99)), 3),
        "results": results,
        "turn_views": turn_views,
    }


def print_summary(summary: dict[str, Any], *, show_replies: bool = False) -> None:
    print(
        f"=== Scenario Suite Report (embedder={summary['backend']}, "
        f"llm_provider={summary['llm_provider']}, "
        f"fallback_order={','.join(summary['llm_fallback_order'])}, "
        f"is_fake_embedder={summary['is_fake']}) ==="
    )
    if show_replies:
        print("\n--- Turn Details & Generated Replies ---")
        for view in summary["turn_views"]:
            print(view)
        print()

    for r in summary["results"]:
        mark = "PASS" if r["passed"] else "FAIL"
        print(f"  [{mark}] {r['id']:36s} ({r['category']}) -> {r['details']}")
    print(
        f"\nSummary: {summary['passed']}/{summary['total']} passed "
        f"(accuracy={summary['accuracy_pct']:.1f}%)"
    )
    print(
        f"Errors: false_speak={summary['false_speak_count']} | "
        f"false_silence={summary['false_silence_count']}"
    )
    print(
        f"Decision Latency (N={summary['latency_samples']}): "
        f"p50={summary['p50_ms']:.3f}ms | p95={summary['p95_ms']:.3f}ms | p99={summary['p99_ms']:.3f}ms"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run SquadChat Agent Service scripted scenario suite")
    parser.add_argument("--file", type=Path, default=DEFAULT_SCENARIOS_PATH)
    parser.add_argument("--backend", choices=("auto", "onnx", "fake"), default="auto")
    parser.add_argument(
        "--show-replies",
        action="store_true",
        help="Print scenario id, message text, decision, and reply or (silent) to console stdout only",
    )
    args = parser.parse_args(argv)
    summary = run_scenarios(args.file, backend=args.backend)
    print_summary(summary, show_replies=args.show_replies)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
