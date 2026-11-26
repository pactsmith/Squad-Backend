# Tuning Guide — Thresholds, Calibration & Starter Data

## 1. Where Tunables Live

Every orchestrator threshold is centralized in [`orchestrator/config.py`](../orchestrator/config.py) inside `OrchestratorThresholds` and clearly marked `# GUESS`:

| Parameter | Default | Role |
| --- | :---: | --- |
| `intent_min_score` | `0.87` | Minimum L2 cosine score for real `multilingual-e5-small` intent match (kept conservative to block gibberish). |
| `intent_min_gap` | `0.015` | Minimum margin between top-1 and top-2 intents; below this -> **silence**. |
| `domain_min_score` | `0.86` | Minimum L2 cosine score for implicit agent domain affinity. |
| `followup_recent_window` | `3` | Look back at most `N` recent messages for conversational followup continuity. |
| `followup_max_words` | `12` | Max word count for a short human reply to qualify as conversational followup. |
| `default_wait_before_speaking_sec` | `6.0` | Grace window before an implicit agent reply posts (cancelled if a human replies first). |
| `default_cooldown_sec` | `30.0` | Minimum interval between two replies by the same agent in the same squad. |
| `default_max_msgs_per_10min` | `4` | Sliding 10-minute message cap per `(squad_id, agent_id)`. |
| `poll_interval_sec` | `2.0` | Supabase REST poll interval (`POLL_INTERVAL_SEC`). |

Override any threshold via environment variables (e.g. `INTENT_MIN_GAP=0.013`, `POLL_INTERVAL_SEC=1.0`, `WAIT_BEFORE_SPEAKING_SEC=8.0`) without editing code.

## 2. How to Measure Threshold Changes

1. Run calibration against held-out cases (`tests/scenarios/calibration.json`, disjoint from `orchestrator/intents/*.json`):
   ```powershell
   .\.venv\Scripts\python.exe scripts\calibrate.py --backend onnx
   ```
   - Watch **Cascade False-Speak** first (agents speaking on wrong intents/noise is the worst failure mode).
   - Remember `joke`, `sarcasm`, and `casual` are collapsed into `"no_action"` at match time so internal confusion among those three never suppresses a genuine non-action signal.
2. Run the end-to-end scripted scenario suite:
   ```powershell
   .\.venv\Scripts\python.exe scripts\run_scenarios.py --backend onnx
   ```
   - Watch incident-style false-silence vs false-speak metrics and `p50` / `p95` latency (`< 50 ms` budget).

## 3. Adding Real Examples Without Leakage

1. Harvest anonymized `text` / `intent` feedback from human review of `shadow_logs/decisions.jsonl`.
2. Add verified utterances to `orchestrator/intents/*.json` or `agents/domains/*.json`. Never copy lines from `tests/scenarios/calibration.json` or `tests/scenarios/scenarios_v1.json`.
3. `CachedMatcher` hashes `orchestrator/intents/*.json` and `agents/domains/*.json` automatically and rebuilds `models/*.npy` on the next run whenever examples change.
4. Keep `rules.py` patterns high-precision (especially for words like `"timeout"` or `"fail"` that appear in Hinglish banter and followup questions).
