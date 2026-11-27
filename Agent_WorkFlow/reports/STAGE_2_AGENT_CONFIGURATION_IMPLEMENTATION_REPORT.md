# Stage 2: Agent Configuration Contract Implementation Report

**Status:** **COMPLETE**

All approved Stage 2 owner decisions have been implemented and verified with focused local tests across both the backend and frontend repositories.

---

## 1. Exact Files Changed and Why

### Backend (`D:\SquadChat\Squad-Backend`)
- `app/schemas/squad.py` — Defined `SUPPORTED_PIPELINE_AGENT_IDS = ("tech-lead", "qa-agent", "product-mgr")` and `DEFAULT_SQUAD_AGENT_IDS = ("tech-lead", "qa-agent")`. Added `validate_permanent_agent_ids` and `normalize_permanent_agent_ids` validators to `SquadCreate` and `SquadUpdate` so omitted/`None` defaults to `["tech-lead", "qa-agent"]`, explicit `[]` stays `[]`, and unsupported or mixed pools are rejected without aliasing.
- `app/db/repositories/squads_repo.py` — Replaced the falsy `or` fallback in `SquadsRepository.create` with explicit `None`/presence checks + `normalize_permanent_agent_ids` so explicit `[]` is preserved, omitted/`None` defaults to `["tech-lead", "qa-agent"]`, `update` validates `permanent_agent_ids` via `validate_permanent_agent_ids`, and `list_for_user`/`get_by_id` preserve `[]`.
- `proposed_migrations/014_create_squad_agent_settings.sql` — Updated the unapplied proposed migration `CHECK` constraint from `('silent', 'balanced', 'proactive')` to `('silent', 'balanced')` (`STATUS: PROPOSED ONLY — DO NOT AUTO-EXECUTE AGAINST LIVE SUPABASE`).
- `tests/test_agent_configuration_contract.py` — Added focused tests for `SquadCreate` and `SquadsRepository` (omitted, `None`, `[]` preservation, `["tech-lead", "qa-agent"]` default, rejection of `backend-eng` and non-pipeline templates, mixed pool rejection, `enabled: False` behavior, and end-to-end resolution through `ChatProcessingService`).
- `tests/test_chat_processing_service.py` — Updated `test_backend_default_group_configuration_resolves_to_approved_pipeline_agents` to verify `SquadCreate()` resolves to `["tech-lead", "qa-agent"]` and passes pipeline configuration resolution.

### Frontend (`D:\SquadChat`)
- `src/data/agentRegistry.js` — Exported `EXECUTABLE_PIPELINE_AGENT_IDS`, `DEFAULT_SQUAD_AGENT_IDS`, `SUPPORTED_CHATTINESS_LEVELS`, `isExecutablePipelineAgent`, and `filterExecutableAgentIds` while preserving all `ALL_AGENTS` display template metadata.
- `src/components/CreateSquadModal.jsx` — Defaulted new squad creation to `DEFAULT_SQUAD_AGENT_IDS` (`['tech-lead', 'qa-agent']`), restricted selectable pool members to `EXECUTABLE_PIPELINE_AGENT_IDS`, kept non-executable templates display-only, and submitted `filterExecutableAgentIds(selectedAgentIds)`.
- `src/components/ManageAgentPoolModal.jsx` — Restricted `CHATTINESS_LEVELS` to `['silent', 'balanced']`, marked legacy `'proactive'` as disabled/unsupported if present, prevented toggling non-executable templates into `selectedIds`, and submitted `filterExecutableAgentIds(selectedIds)` on save.
- `src/data/chatStore.js` — Defaulted omitted/`null` `permanentAgentIds` in `createSquad` to `['tech-lead', 'qa-agent']`, preserved explicit `[]` in `createSquad`, hydration (`loadSquadsFromSupabase`), and realtime updates (`handleScopedSquadDelta`), removed the `['backend-eng', 'qa-agent']` hydration fallback, and filtered non-executable IDs via `filterExecutableAgentIds`.
- `src/data/apiService.js` — Updated `createSquad` to default omitted/`null` to `['tech-lead', 'qa-agent']` while preserving `[]` and filtering non-executable IDs, updated `updatePermanentAgents` to filter non-executable IDs, and updated `upsertSquadAgentSettings` to explicitly reject `'proactive'` chattiness.
- `tests/agentUi.test.js` — Updated `ManageAgentPoolModal` chattiness assertions for `'silent'`/`'balanced'` and `'proactive'` rejection, added Stage 2 tests for `CreateSquadModal`, `chatStore.createSquad`, and `chatStore.loadSquadsFromSupabase` hydration preserving `[]`, and fixed Vite file-watcher / React 18 `MessagePort` teardown so the test exits naturally.

---

## 2. Contract Semantics Implemented

- **Omitted / `None` / `[]`:**
  - **Squad creation (`SquadCreate`, `SquadsRepository.create`, `chatStore.createSquad`, `apiService.squads.createSquad`):** Omitted or `None` resolves to `["tech-lead", "qa-agent"]`. Explicit `[]` is preserved as `[]` (no `or` fallback).
  - **Hydration & runtime resolution (`chatStore`, `GroupAgentConfigResolver`):** Explicit `[]` is preserved as explicit silence (`agents=[]`).
- **Default pool:** `["tech-lead", "qa-agent"]` (both canonical pipeline agents).
- **`backend-eng` and template handling:**
  - Canonical executable IDs are strictly `tech-lead`, `qa-agent`, and `product-mgr`.
  - `backend-eng` and other non-pipeline display templates (`security-agent`, `database-arch`, `workspace-router`, `frontend-eng`, etc.) remain in `ALL_AGENTS` for display only, are not selectable/submittable as executable pool members in the UI, are not aliased to `tech-lead`, and are rejected (including mixed valid/invalid pools) by `SquadCreate`, `SquadsRepository`, and `GroupAgentConfigResolver`.
- **`proactive` handling:**
  - Marked unsupported in `ManageAgentPoolModal.jsx`, rejected by `apiService.agents.upsertSquadAgentSettings`, rejected by `GroupAgentConfigResolver` with `unsupported_group_configuration`, and removed from `proposed_migrations/014_create_squad_agent_settings.sql`.
  - `silent`, `balanced`, and `enabled: false` behavior remains unchanged.

---

## 3. Migration Notes

- Updated unapplied `proposed_migrations/014_create_squad_agent_settings.sql` (`CHECK (chattiness IN ('silent', 'balanced'))`).
- Already-applied migrations in `migrations/` were not rewritten.
- Note: `tests/rls/agent_schema_tests.sql` contains `'proactive'` fixtures from Stage 1/schema authoring; if `014_create_squad_agent_settings.sql` is applied later, those SQL test fixtures should be updated to `'balanced'`/`'silent'` before running RLS SQL tests against a live DB.

---

## 4. Tests Executed and Actual Results

1. **Backend focused suite:**
   `D:\SquadChat\Squad-Backend\Agent_WorkFlow\.venv\Scripts\python.exe -m pytest tests/test_agent_configuration_contract.py tests/test_chat_processing_service.py Agent_WorkFlow/tests/test_worker.py`
   - **Result:** **51 passed** in `0.72s` (exit code `0`).
2. **Backend Stage 1 auth/membership suite (`tests/test_auth_membership.py`):**
   - **Result:** **Not run** in `Agent_WorkFlow\.venv` (`ModuleNotFoundError: No module named 'fastapi'`; `Squad-Backend\.venv` has `fastapi` and `supabase_auth` without `pytest`).
3. **Frontend focused Stage 2 UI/store/API test (`node --test tests/agentUi.test.js`):**
   - **Result:** **1 passed** (`Part A`, `1620.9414ms`), total `2846.7846ms`, exited naturally with exit code `0`.
4. **Lint / Diff check:**
   - `git -C D:\SquadChat diff --check`: exit code `0`.
   - `git -C D:\SquadChat\Squad-Backend diff --check`: exit code `0`.

---

## 5. Git Branch, HEAD, and Safety Confirmations

| Repository | Branch | HEAD Before | HEAD After |
|---|---|---|---|
| Outer `D:\SquadChat` | `feat/agent-ui` | `9af3df9f0afc1a23c3e01d2aa105dfa12dc40e4e` | `9af3df9f0afc1a23c3e01d2aa105dfa12dc40e4e` |
| Nested `D:\SquadChat\Squad-Backend` | `feat/agent-schema-pr` | `42bf216361c1ded525c548508ce6de805e48f201` | `42bf216361c1ded525c548508ce6de805e48f201` |

- **Unstaged and uncommitted:** Confirmed; no `git add`, `git commit`, `git push`, `git reset`, `git clean`, `checkout`, `stash`, `rebase`, or `amend` was executed.
- **No runtime wiring or live calls:** Confirmed; no message endpoint, frontend gateway, `Agent_WorkFlow` runtime invocation, live Supabase/DB, Redis, or external LLM provider was connected or called.
