# SquadChat Agent Service

Turn-taking orchestrator and specialized agents for **SquadChat** that participate alongside humans in squad chats, defaulting to **silence** when uncertain.

## Setup (Local Virtual Environment)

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

Copy `.env.example` to `.env` if running locally with overrides (`DRY_RUN=true` and `LLM_PROVIDER=fake` are the safe defaults).

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

## Directory Layout

- `contracts/` — JSON Schemas (`decision_input.json`, `decision_output.json`) and runtime validator
- `orchestrator/` — `rules.py`, `embeddings.py`, `classifier.py` (stub), `config.py`, `policy.py`, `cooldown.py`, `intents/*.json` implemented
- `agents/` — `base.py`, `techlead.py` (`tech-lead`), `qa.py` (`qa-agent`), `product.py` (`product-mgr`), `profiles/`, `prompts/`, `domains/` implemented
- `tools/` — `registry.py`, `github_tool.py`, `mcp_client.py` (read-only offline stubs; destructive actions rejected)
- `llm/` — `client.py` single adapter supporting `fake` (default), `ollama`, and OpenAI-compatible HTTP
- `io/` — `source.py`, `local_source.py`, `supabase_listener.py`, `supabase_writer.py` (`DRY_RUN=true` default, mock-tested)
- `logging/` — *(planned)* local JSONL shadow decision logger (`shadow_log.py`)
- `scripts/` — `export_models.py`, `download_models.sh` (exports/quantizes `intfloat/multilingual-e5-small` into gitignored `models/`)
- `proposed_migrations/` — *(planned)* SQL DDL proposals for review (never auto-executed)
- `tests/` — `test_contracts.py`, `test_rules.py`, `test_embeddings.py`, `test_calibration_data.py`, `test_policy.py`, `test_llm_client.py`, `test_agents.py`, `test_io.py` (`scenarios/` planned)
- `docs/` — `ASSUMPTIONS.md` (`DESIGN.md` and `TUNING.md` planned)
