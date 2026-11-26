# Assumptions & Open Decisions — SquadChat Agent Service

Every assumption made during implementation is recorded here for review.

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
   - Do **not** add `client_message_id` or `depth` columns to live `public.messages`.
   - Derive idempotency deterministically from `messages.id` (e.g., `agent-<agent_id>-<trigger_message_id>`), and put any genuinely needed schema changes in `proposed_migrations/` for review.

## Step 3: Embedding Layer & Starter Datasets

1. **ONNX Export & Quantization Mode**: `scripts/export_models.py` documents exact `optimum-cli` commands (`--mode optimum`) and also supports `--mode download-onnx` (fetching Hugging Face's official `onnx/model.onnx` for `intfloat/multilingual-e5-small` + running `onnxruntime.quantization.quantize_dynamic` to int8) so inference requires only `onnxruntime` + `tokenizers` without PyTorch in the runtime venv.
2. **Real Model Tensor Verification**: Inspected `model.onnx` (448.48 MB) and `model_quantized.onnx` (112.63 MB) directly — inputs are `input_ids`, `attention_mask`, `token_type_ids`; output is `last_hidden_state` (`[batch, seq_len, 384]`).
3. **Top-2 Mean Intent Scoring**: Instead of averaging all examples per intent into a single centroid (which blurs mixed Hinglish + English clusters), `CachedMatcher.score_labels` takes the mean of the top-2 cosine similarities per label against L2-normalized exemplars cached in gitignored `models/*.npy`.
4. **Threshold Guesses (`orchestrator/config.py`)**: `intent_min_score=0.87`, `intent_min_gap=0.015`, `domain_min_score=0.86`, and FakeEmbedder thresholds (`0.25` / `0.03` / `0.22`) are starter guesses needing shadow-log calibration.
5. **Synthetic Data**: All 7 intent files (`orchestrator/intents/*.json`) and 3 domain files (`agents/domains/*.json`) are synthetic (`"synthetic": true`) starter sets awaiting human review.

