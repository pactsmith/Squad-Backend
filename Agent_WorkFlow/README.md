# SquadChat Agent Service

Turn-taking orchestrator and specialized agents (`tech-lead`, `qa-agent`, `product-mgr`) for **SquadChat** that participate alongside humans in squad chats, defaulting to **silence** when uncertain.

---

## 1. Setup (Local Virtual Environment)

Run all commands inside `Agent_WorkFlow/` using a dedicated Python virtual environment (never install packages globally):

```powershell
# Windows PowerShell
cd D:\SquadChat\Squad-Backend\Agent_WorkFlow
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

```bash
# macOS / Linux
cd Squad-Backend/Agent_WorkFlow
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Copy `.env.example` to `.env` if overriding defaults locally (`.env` is gitignored; `DRY_RUN=true` and `LLM_PROVIDER=fake` are the safe defaults).

### Optional: Export / Download Local ONNX INT8 Embedding Model

By default, if `models/multilingual-e5-small-int8` is absent, the service falls back to a deterministic `FakeEmbedder` (`EMBEDDER_BACKEND=auto`). To run the real quantized `intfloat/multilingual-e5-small` ONNX model locally on CPU:

```powershell
# Lightweight path (downloads official ONNX + quantizes to int8 with onnxruntime; no PyTorch needed)
.\.venv\Scripts\python.exe scripts\export_models.py --mode download-onnx

# Full Optimum CLI export path (requires requirements-export.txt: optimum[onnxruntime], transformers, torch)
pip install -r requirements-export.txt
.\.venv\Scripts\python.exe scripts\export_models.py --mode optimum
```

Generated model artifacts live in `models/` and `.npy` caches, all gitignored.

---

## 2. Running Locally (Fake LLM Default — Zero Cost)

Replay the scripted scenario fixture offline with `FakeLLMProvider`, hash-only JSONL shadow logging, and `DRY_RUN=true` Supabase writer:

```powershell
.\.venv\Scripts\python.exe main.py --replay tests\scenarios\scenarios_v1.json
```

Evaluate a single `decision_input.json` turn via stdin:

```powershell
type tests\scenarios\sample_input.json | .\.venv\Scripts\python.exe main.py --eval-json
```

Run the opt-in local worker once against a fixture:

```powershell
.\.venv\Scripts\python.exe worker.py --run-local
```

Without `--run-local`, the worker is disabled. This local entrypoint uses `FakeEmbedder`, the fake LLM provider, and an explicitly dry-run `SupabaseWriter`; it reads only the local fixture and makes no Supabase connection. A local JSON fixture can be selected with `--fixture <path>`.

---

## 3. Running With Local Ollama

1. Start Ollama locally and pull your preferred model (e.g. `ollama pull qwen2.5:3b`).
2. Configure `.env` (no model names are hardcoded in code):
   ```dotenv
   LLM_PROVIDER=ollama
   LLM_FALLBACK_ORDER=ollama,fake
   OLLAMA_BASE_URL=http://127.0.0.1:11434
   OLLAMA_MODEL=qwen2.5:3b
   LLM_TIMEOUT_SEC=15.0
   ```
3. Run `--replay` or `--eval-json` as above.

*(To use Groq, OpenRouter, or any OpenAI-compatible HTTP endpoint, set `LLM_PROVIDER=openai_compat`, `OPENAI_COMPAT_BASE_URL`, `OPENAI_COMPAT_API_KEY`, and `OPENAI_COMPAT_MODEL` in `.env`.)*

---

## 4. Enabling Supabase IO (DRY_RUN First)

`SupabaseWriter` enforces two safety gates and writes **nothing** by default:

1. **Dry-Run First (recommended verification)**:
   Set `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, and keep:
   ```dotenv
   DRY_RUN=true
   ALLOW_SUPABASE_WRITE=false
   POLL_INTERVAL_SEC=2.0
   ```
   `SupabaseWriter.write_reply()` logs the deterministic `messages.id` (`agent-<agent_id>-<trigger_id>`) without touching the database.
2. **Explicit Live Write Opt-In**:
   Only when ready for live inserts against `public.messages` (matching migrations `002`, `009`, `011`), explicitly set **both**:
   ```dotenv
   DRY_RUN=false
   ALLOW_SUPABASE_WRITE=true
   ```

*(Any schema proposals live in `proposed_migrations/` for manual review and are never executed automatically.)*

---

## 5. Running Tests, Calibration & Scenario Benchmarks

```powershell
# Full offline unit + integration test suite
.\.venv\Scripts\python.exe -m pytest -v

# Run 16 scripted Hinglish/English multi-turn & incident scenarios (accuracy + p50/p95 latency)
.\.venv\Scripts\python.exe scripts\run_scenarios.py

# Run 73-case threshold calibration report
.\.venv\Scripts\python.exe scripts\calibrate.py
```

---

## 6. Directory Layout

- `contracts/` — JSON Schemas (`decision_input.json`, `decision_output.json`) and runtime validator
- `orchestrator/` — `rules.py`, `embeddings.py`, `classifier.py` (SetFit stub), `policy.py`, `cooldown.py`, `config.py`, `intents/*.json`
- `agents/` — `base.py`, `techlead.py` (`tech-lead`), `qa.py` (`qa-agent`), `product.py` (`product-mgr`), `profiles/`, `prompts/`, `domains/`
- `tools/` — `registry.py`, `github_tool.py`, `mcp_client.py` (read-only offline stubs; destructive actions rejected)
- `llm/` — `client.py` single adapter supporting `fake` (default), `ollama`, and OpenAI-compatible HTTP
- `io/` — `source.py`, `local_source.py`, `supabase_listener.py`, `supabase_writer.py` (`DRY_RUN=true` default)
- `logging/` — `shadow_log.py` local JSONL decision logger (hashes text by default; gitignored)
- `squad_loader.py` — safe loader isolating `io/` and `logging/` from Python stdlib collisions
- `scripts/` — `export_models.py`, `download_models.sh`, `calibrate.py`, `run_scenarios.py`
- `proposed_migrations/` — `012_create_agent_shadow_logs.sql` (review SQL only; never executed)
- `tests/` — unit tests (`test_*.py`) and scripted scenarios (`scenarios/calibration.json`, `scenarios/scenarios_v1.json`)
- `docs/` — [DESIGN.md](docs/DESIGN.md), [TUNING.md](docs/TUNING.md), [ASSUMPTIONS.md](docs/ASSUMPTIONS.md)
