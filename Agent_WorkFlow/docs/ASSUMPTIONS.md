# Assumptions & Open Decisions — SquadChat Agent Service

Every assumption and unverified/guessed value is recorded here for review.

## Step 1: Scaffold & Contracts (Approved at Checkpoint 1)

1. **Root Folder Location**: All `agent-service` files live at `D:\SquadChat\Squad-Backend\Agent_WorkFlow\` inside `Squad-Backend` on branch `feat/agent-service`.
2. **Naming Alignment**: All references to the old name "Synapse" are normalized to **SquadChat**.
3. **Stdlib `io` and `logging` Collision Prevention**: Python reserves built-in `io` and stdlib `logging`. `Agent_WorkFlow/io/*.py` and `Agent_WorkFlow/logging/shadow_log.py` are kept at their exact spec paths without shadowing stdlib, and loaded safely via `squad_loader.py` (`load_io`, `load_logging`) under `squad_io.*` / `squad_logging.*` namespaces.
4. **Urgency Field Type in `decision_output.json`**: `urgency` uses constrained string enum `"low" | "medium" | "high" | "critical"`.
5. **Strict Contract Invariants**:
   - `settings.max_agent_depth` is capped at `1` (`0..1`).
   - `message.created_at` and top-level `timestamp` require RFC 3339 / ISO 8601 `date-time` with timezone (`Z` or offset), checked in `contracts/validator.py` via stdlib `datetime.fromisoformat`.
   - `validate_decision_output` enforces `silenced=True => replies == []`.
6. **TechLead Agent Identity (Confirmed by User)**:
   - Use `"tech-lead"` with display name `"Tech Lead"` (user will add it to frontend `agentRegistry.js`).
   - Existing IDs from `D:\SquadChat\src\data\agentRegistry.js`: `"qa-agent"` (`"QA Agent"`) and `"product-mgr"` (`"Product Manager"`).
7. **Live Schema & Idempotency (Confirmed by User)**:
   - Inspected `migrations/002_create_messages_table.sql` (line 6: `id TEXT PRIMARY KEY`), `009`, and `011`.
   - Do **not** add `client_message_id` or `depth` columns to live `public.messages`.
   - Derive idempotency deterministically from `messages.id` (`agent-<agent_id>-<trigger_message_id>`), using PostgREST `Prefer: resolution=ignore-duplicates,return=representation` backed by `messages.id` `PRIMARY KEY`.

## Steps 2–5: Rules, Embeddings, Calibration & LLM Adapter

1. **ONNX Export & Quantization Mode**: `scripts/export_models.py` documents exact `optimum-cli` commands (`--mode optimum`) and also supports `--mode download-onnx` (fetching Hugging Face's official `onnx/model.onnx` for `intfloat/multilingual-e5-small` + running `onnxruntime.quantization.quantize_dynamic` to int8) so inference requires only `onnxruntime` + `tokenizers` without PyTorch in the runtime venv.
2. **Real Model Tensor Verification**: Inspected `model.onnx` (448.48 MB) and `model_quantized.onnx` (112.63 MB) directly — inputs are `input_ids`, `attention_mask`, `token_type_ids`; output is `last_hidden_state` (`[batch, seq_len, 384]`).
3. **Top-2 Mean Intent Scoring & `no_action` Merge**: `CachedMatcher.score_labels` takes the mean of top-2 cosine similarities per label against `.npy`-cached L2 exemplars; `joke`, `sarcasm`, and `casual` collapse into `"no_action"` at match time (`INTENT_COLLAPSE_MAP`).
4. **Threshold Guesses (`orchestrator/config.py`)**: All numeric thresholds (`intent_min_score=0.87`, `intent_min_gap=0.015`, `domain_min_score=0.86`, `followup_recent_window=3`, `followup_max_words=12`, `default_wait_before_speaking_sec=6.0`, `default_cooldown_sec=30.0`, `default_max_msgs_per_10min=4`, `poll_interval_sec=2.0`, FakeEmbedder `0.25/0.03/0.22`) are starter guesses requiring shadow-log tuning.
5. **Synthetic Data**: All 7 `orchestrator/intents/*.json`, 3 `agents/domains/*.json`, `tests/scenarios/calibration.json`, and `tests/scenarios/scenarios_v1.json` datasets are synthetic (`"synthetic": true`) starter fixtures needing human review.

## Steps 6–10: Agents, IO, Shadow Log, Scenarios & Docs

1. **Supabase Writer Guard**: Even when `DRY_RUN=false`, `SupabaseWriter` refuses live HTTP writes unless `ALLOW_SUPABASE_WRITE=true` is explicitly set in env alongside non-placeholder `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`.
2. **Proposed Migrations**: `proposed_migrations/012_create_agent_shadow_logs.sql` is DDL for human review only and has not been executed against live Supabase.
3. **Poll Interval Assumption**: `POLL_INTERVAL_SEC` defaults to `2.0s` (`# GUESS`) when running the REST polling listener rather than a persistent Supabase Realtime WebSocket subscription in Python.
