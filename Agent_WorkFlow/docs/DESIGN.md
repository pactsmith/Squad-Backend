# SquadChat Agent Service — Architecture & Cascade Design

## 1. End-to-End Turn-Taking Cascade

Every inbound message runs through a strict, fail-silent cascade inside `main.py` (`AgentServicePipeline.process_turn`):

1. **Contract Validation (`contracts/validator.py`)**
   - Input validated against `contracts/decision_input.json` (strict `max_agent_depth <= 1`, timezone-aware ISO `created_at`).
2. **Safety Guards (`orchestrator/cooldown.py`, `orchestrator/policy.py`)**
   - **Single-Instance Guard (`SingleInstanceLock`)**: Prevents two service processes from replying simultaneously.
   - **Deduplication (`BoundedDedupeCache`)**: Drops duplicate `(squad_id, message_id)` deliveries.
   - **Agent Loop Guard**: Ignores `is_agent=True` messages at `depth >= max_agent_depth` (`<= 1`).
3. **Deterministic Rules Layer (`orchestrator/rules.py`)**
   - Sub-millisecond regex/token checks:
     - `@mention` of an enabled agent & `reply_to` an agent -> immediate speak candidate (`reply`).
     - Empty/whitespace, emoji-only, laughter/jokes (`lol`, `haha`, `😂`, `mazak` with `"mazak nahi"` negation), very short acks (`ok`, `haan`, `theek hai`), `reply_to` a human message, and human-to-human Hinglish addressing (`Rohan tumne...`, `Priya aap...`) -> immediate **silence**.
     - Unambiguous blockers (`502/500/503`, `OOMKilled`, `deadlock`, `crash`, `nahi chal raha`) + contextual failure signals (`timeout`/`fail`/`error` paired with prod/service context, excluding ticket questions like `cal-fu-03`) -> `blocker`.
     - Structured open questions (`?` + `kya hum ... ya ...` / `kisi ko pata` / `how do we`) -> `open_question`.
     - State-based followup: short human message (`<= 12` words) within `followup_recent_window=3` turns of an agent message, not addressing or replying to a human -> `followup` to that agent.
4. **Embedding Layer (`orchestrator/embeddings.py`, `orchestrator/classifier.py`)**
   - Runs ONLY when rules return `pass_to_embeddings` (or to score candidate domains).
   - `intfloat/multilingual-e5-small` dynamic INT8 ONNX (`CPUExecutionProvider`) loaded once at startup (`FakeEmbedder` fallback offline).
   - Preprocessing: `"query: "` prefix, `max_length=64`, mask-weighted mean pooling, L2 normalization, dot-product cosine similarity against `.npy`-cached intent/domain exemplars.
   - Collapses `joke`, `sarcasm`, and `casual` at match time into `"no_action"`.
   - Enforces `intent_min_score=0.87` and `intent_min_gap=0.015` (defaults to **silence** when uncertain).
   - `SetFitClassifierStub` (`orchestrator/classifier.py`) sits ready for future supervised fine-tuning.
5. **Policy, Cooldown & Wait Window (`orchestrator/policy.py`, `orchestrator/cooldown.py`)**
   - Combines relevance, need, interruption cost, `min_confidence`, `cooldown_sec`, and `max_msgs_per_10min`.
   - Enforces mode ceiling: `@mention` / `reply_to` -> `reply` (`interrupt` if critical + configured); implicit match -> `suggest` or `react` only.
   - Selects one lead (`is_lead=True`); secondary agents only speak if distinct and permitted by `max_replies_per_turn`.
   - `decide_with_wait` waits `wait_before_speaking_sec` (default `6.0s` for implicit triggers) and cancels if a human answers in the meantime.
6. **Agent Generation & Read-Only Tools (`agents/`, `tools/`, `llm/client.py`)**
   - `TechLeadAgent` (`tech-lead`), `QAAgent` (`qa-agent`), `ProductAgent` (`product-mgr`) inject mode/urgency/verbosity length rules and allow `"pass"`.
   - `LLMClient.generate(system, messages, stream=True)` routes via `"fake"` (default), `"ollama"`, or `"openai_compat"` with fallback order, timeouts, and redacted `INFO` logs.
   - Destructive tool calls raise `DestructiveToolError`.
7. **Shadow Logging & Idempotent IO (`logging/shadow_log.py`, `io/`, `squad_loader.py`)**
   - Logs every decision to gitignored JSONL storing SHA-256 `text_hash` (plaintext omitted unless `SHADOW_LOG_INCLUDE_TEXT=true`).
   - `SupabaseWriter` defaults to `DRY_RUN=true` and refuses live inserts unless `ALLOW_SUPABASE_WRITE=true` + `DRY_RUN=false`.
   - Live `public.messages` rows match migrations `002`, `009`, `011` with `id TEXT PRIMARY KEY` (`002_create_messages_table.sql:6`), enabling native PostgREST `ignore-duplicates` idempotency (`agent-<agent_id>-<trigger_msg_id>`) without extra schema columns.
   - `squad_loader.py` isolates `io/` and `logging/` from Python's built-in `io` and stdlib `logging`.

## 2. Listener Poll Interval & Total Worst-Case Delay Budget

- **Configured Listener Poll Interval**: `POLL_INTERVAL_SEC = 2.0s` (`orchestrator/config.py`, `.env.example`, `io/supabase_listener.py`).
- **Typical Latency (Implicit Trigger)**:
  - Poll lag: `0.0s – 2.0s` (`POLL_INTERVAL_SEC`)
  - Rules + ONNX INT8 decision: `~0.005s – 0.015s`
  - Human grace window: `6.0s` (`wait_before_speaking_sec`)
  - Fake LLM + Dry-Run write: `< 0.005s` (or `~1–5s` with local Ollama)
  - **Typical total (implicit)**: `~6.0s – 10.0s` (`~2.0s – 4.0s` for explicit `@mention`, which has `wait_sec=0.0s`).
- **Worst-Case Delay (Under Full Poll + Max Wait + Single-Attempt Timeouts)**:
  - `POLL_INTERVAL_SEC (2.0s)` + `decision (0.02s)` + `wait_before_speaking_sec (6.0s)` + `LLM_TIMEOUT_SEC (15.0s)` + `SupabaseWriter timeout (10.0s)` = **`~33.0s`** (excluding multi-retry HTTP backoff sleeps if transient 5xx retries are also triggered).
