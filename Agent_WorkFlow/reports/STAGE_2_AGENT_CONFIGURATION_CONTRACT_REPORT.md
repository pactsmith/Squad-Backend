# Stage 2: Agent Configuration Contract Report

**Status:** **BLOCKED — OWNER DECISION REQUIRED**

Stage 2 completed the full read-only contract audit, documented the agent-configuration contract, and added non-dependent contract tests. Semantic changes to backend/frontend defaults (`backend-eng`, default agent pools, empty-list fallback in `SquadsRepository.create`, and `proactive` chattiness) were intentionally **not** implemented because unresolved product decisions require project-owner approval.

---

## 1. Read-Only Contract Audit

### Backend Agent Registries, Schemas, and Defaults
- **Executable Pipeline Registry (`Agent_WorkFlow/main.py` — `build_default_agents`):**
  Supports exactly three agents:
  - `tech-lead` (`TechLeadAgent`)
  - `qa-agent` (`QAAgent`)
  - `product-mgr` (`ProductAgent`)
- **Proposed Schema Constraint (`proposed_migrations/014_create_squad_agent_settings.sql`):**
  `squad_agent_settings.agent_id` has `CHECK (agent_id IN ('tech-lead', 'qa-agent', 'product-mgr'))`, and `chattiness` has `CHECK (chattiness IN ('silent', 'balanced', 'proactive'))`.
- **Group Creation Schema (`app/schemas/squad.py` — `SquadCreate`):**
  `permanent_agent_ids: Optional[List[str]] = Field(default_factory=lambda: ["backend-eng", "qa-agent"])`
- **Group Repository (`app/db/repositories/squads_repo.py` — `SquadsRepository.create`):**
  Line 79 sets `"permanent_agent_ids": squad_data.get("permanent_agent_ids") or squad_data.get("permanentAgentIds", ["backend-eng", "qa-agent"])`.
  Because Python `or` treats `[]` as falsy, passing an explicit empty list `[]` for `permanent_agent_ids` without `permanentAgentIds` falls back to `["backend-eng", "qa-agent"]`.
- **Legacy Runner (`app/services/agents/mock_runner.py` — `MockAgentRunner.AGENT_METADATA`):**
  Contains legacy/non-pipeline IDs: `workspace-router`, `backend-eng`, `qa-agent`, `security-agent`, `database-arch`, `frontend-eng`.
- **Database Migration (`migrations/001_init_auth_and_rbac.sql`):**
  `squads.permanent_agent_ids TEXT[] DEFAULT ARRAY[]::TEXT[]`.
- **Group Config Resolver (`app/services/chat_processing_service.py` — `GroupAgentConfigResolver`):**
  - Validates `permanent_agent_ids` / `permanentAgentIds` against `pipeline.agents`.
  - Rejects unsupported IDs (and mixed pools) with `UnsupportedAgentConfigurationError` (`unsupported_agent_configuration`).
  - Treats omitted/`None`/`[]` `permanent_agent_ids` as `[]` (explicit silence).
  - Rejects `chattiness == "proactive"` with `UnsupportedGroupSettingError` (`unsupported_group_configuration`).
  - Maps `chattiness == "silent"` or `enabled == False` to omitting the agent from the resolved pipeline list.

### Frontend Templates and Group Creation Settings
- **Template Registry (`src/data/agentRegistry.js` — `ALL_AGENTS`):**
  Defines 15 display templates (`status: 'Template'`), including `workspace-router`, `backend-eng`, `tech-lead`, `qa-agent`, `product-mgr`, `security-agent`, `database-arch`, `performance-analyst`, `research-agent`, `content-strat`, `market-analyst`, `frontend-eng`, `security-auditor`, `data-analyst`, `devops-agent`, `ux-researcher`.
- **Group Creation UI (`src/components/CreateSquadModal.jsx`):**
  - Defaults `selectedAgentIds` to `[]`.
  - Displays `Object.values(ALL_AGENTS).filter(a => a && a.id !== 'workspace-router').slice(0, 6)`, which includes `backend-eng`, `tech-lead`, `qa-agent`, `product-mgr`, `security-agent`, and `database-arch`.
- **Store & API (`src/data/chatStore.js`, `src/data/apiService.js`):**
  - `chatStore.createSquad` defaults `permanentAgentIds` to `[]`.
  - `apiService.squads.createSquad` persists `permanent_agent_ids: permanentAgentIds || []`.
  - `chatStore` hydration fallback (line 231) falls back to `existingSquad.permanentAgentIds || ['backend-eng', 'qa-agent']` when neither `permanent_agent_ids` nor `permanentAgentIds` is an array.
- **Agent Pool Modal (`src/components/ManageAgentPoolModal.jsx`):**
  - `LIVE_ORCHESTRATION_AGENT_IDS = ['tech-lead', 'qa-agent', 'product-mgr']`
  - `CHATTINESS_LEVELS = ['silent', 'balanced', 'proactive']`
  - Allows toggling any template in `ALL_AGENTS` for `permanentAgentIds`, while restricting orchestration settings to `LIVE_ORCHESTRATION_AGENT_IDS`.

---

## 2. Decision Gate: `backend-eng` & Unresolved Product Decisions

### `backend-eng` Audit Findings
1. **Where it is created or selected:**
   - Default in `SquadCreate.permanent_agent_ids` (`["backend-eng", "qa-agent"]`) and `SquadsRepository.create` fallback.
   - Hydration fallback in `src/data/chatStore.js` (`['backend-eng', 'qa-agent']`).
   - Selectable in `CreateSquadModal.jsx` and `ManageAgentPoolModal.jsx` via `ALL_AGENTS`.
   - Present in legacy `MockAgentRunner.AGENT_METADATA` and `tests/test_api.py`.
2. **How it is treated:**
   - Treated as an executable agent ID in legacy `MockAgentRunner` and backend `SquadCreate` defaults, and as a display template (`status: 'Template'`) in `agentRegistry.js`.
3. **Documented intended meaning:**
   - `Agent_WorkFlow/docs/ASSUMPTIONS.md` confirms `tech-lead`, `qa-agent`, and `product-mgr` as the pipeline agents, and does **not** define `backend-eng`.
   - `Agent_WorkFlow/reports/UNIVERSAL_CHAT_INTEGRATION_READINESS_AUDIT.md` explicitly notes that `backend-eng` is unresolved and must not be aliased to `tech-lead` without an owner decision.
4. **Observed mismatch with pipeline registry:**
   - `AgentServicePipeline` only registers `tech-lead`, `qa-agent`, and `product-mgr`. Any squad created with `SquadCreate` defaults (`["backend-eng", "qa-agent"]`) is rejected by `GroupAgentConfigResolver` with `unsupported_agent_configuration` before pipeline execution.

### Options & Consequences for `backend-eng`
- **Option A — Change backend defaults to a supported pipeline pool (e.g., `["tech-lead", "qa-agent"]` or `[]`) and stop offering `backend-eng` as an executable pool member:**
  - *Consequence:* All newly created backend squads are immediately pipeline-compatible without adding a new specialist; existing stored squads containing `backend-eng` would still require migration or explicit handling.
- **Option B — Implement and register a dedicated `backend-eng` specialist in `Agent_WorkFlow` (plus update migration 014 CHECK constraint):**
  - *Consequence:* Preserves `["backend-eng", "qa-agent"]` defaults, but requires new domain exemplars, prompt, profile, tests, and schema constraint update.
- **Option C — Explicit one-time migration/mapping of legacy `backend-eng` to `tech-lead` (only if owner-approved):**
  - *Consequence:* Eliminates `backend-eng` as a separate specialist; must be an explicit product decision rather than silent aliasing.

### Other Required Owner Decisions
1. **Default agent pool for newly created groups:** Should omitted `permanent_agent_ids` in `SquadCreate` / `SquadsRepository.create` default to `[]` (matching `001_init_auth_and_rbac.sql` and `CreateSquadModal.jsx`) or a specific supported pool (e.g., `["tech-lead", "qa-agent"]`)?
2. **Empty-list (`[]`) semantics:** Confirm that `permanent_agent_ids: []` means **explicit silence** (valid group with zero active agents, as currently implemented in `GroupAgentConfigResolver`), and approve fixing `SquadsRepository.create` so `[]` is preserved instead of replaced by `or` fallback.
3. **`proactive` chattiness:** Decide whether to remove/disable `"proactive"` in the frontend UI (`ManageAgentPoolModal.jsx` / `apiService.js`) and migration 014, or define concrete pipeline semantics for `"proactive"` in a later stage.

---

## 3. Agent Configuration Contract Summary

| Aspect | Current Contract / Behavior | Status |
|---|---|---|
| **Canonical Pipeline Agent IDs** | `tech-lead`, `qa-agent`, `product-mgr` | Established (`Agent_WorkFlow/main.py`) |
| **Frontend Template IDs** | `ALL_AGENTS` contains 15 display templates; non-pipeline IDs (`backend-eng`, `security-agent`, `database-arch`, `workspace-router`, etc.) are **not** executable pipeline IDs | Mismatch in `CreateSquadModal` / `ManageAgentPoolModal` |
| **Unsupported / Mixed Pools** | Any unsupported ID or mixed valid/invalid pool is rejected as a whole with `unsupported_agent_configuration`; no silent aliasing or partial execution | Enforced in `GroupAgentConfigResolver` |
| **Omitted / `None` / `[]` Agent List** | Resolves to `agents=[]` (explicit silence; invokes pipeline with `agents=[]`) in `GroupAgentConfigResolver`; `SquadsRepository.create` still has `or` fallback to `["backend-eng", "qa-agent"]` | Blocked on owner default/empty-list confirmation |
| **Group Settings** | `permanent_agent_ids` / `permanentAgentIds` (`list[str]`), `agent_settings` (`list[dict]` with `agent_id`, `enabled`, `chattiness`, `wait_before_speaking_sec`, `max_msgs_per_10min`, `cooldown_sec`), `pipeline_settings` (allow-listed keys), `governance.allowMemberAgentInvoking` (`bool`) | Enforced in `GroupAgentConfigResolver` |
| **`proactive` Chattiness** | **Unsupported** in the current pipeline; explicitly rejected with `unsupported_group_configuration`. `silent` disables the agent; `balanced` uses standard profile behavior | Enforced in `GroupAgentConfigResolver`; UI still exposes `proactive` |

---

## 4. Files Changed and Why

- **Added:** `Squad-Backend/tests/test_agent_configuration_contract.py` — Focused local contract tests covering all 3 supported pipeline agent IDs, non-pipeline frontend template IDs, mixed valid/invalid pools, omitted/`None`/`[]` agent lists, `proactive` rejection vs `silent`/`balanced`, deterministic non-mutating resolution, and no silent aliasing of `backend-eng`.
- **Added:** `Squad-Backend/Agent_WorkFlow/reports/STAGE_2_AGENT_CONFIGURATION_CONTRACT_REPORT.md` — This Stage 2 audit, decision gate, and contract report.
- **Unchanged:** `SquadCreate`, `SquadsRepository.create`, `GroupAgentConfigResolver`, `ChatProcessingService`, Stage 1 `app/security/*`, frontend files, routes, and migrations.

---

## 5. Tests Executed and Actual Results

All tests ran locally using fakes/mocks (no live Supabase, database, Redis, external API, or LLM provider calls):

1. `tests/test_agent_configuration_contract.py` + `tests/test_chat_processing_service.py` + `Agent_WorkFlow/tests/test_worker.py` (via `Agent_WorkFlow\.venv\Scripts\python.exe -m pytest`): **48 passed** (21 + 23 + 4).
2. `tests/test_auth_membership.py`: Not runnable in `Agent_WorkFlow\.venv` (`ModuleNotFoundError: No module named 'fastapi'`); `Squad-Backend\.venv` has `fastapi` and `supabase_auth` but not `pytest`.
3. `git diff --check` (both outer `D:\SquadChat` and nested `D:\SquadChat\Squad-Backend`): **passed** (exit code 0).

---

## 6. Git Branch, HEAD, and Safety Confirmations

| Repository | Branch | HEAD Before | HEAD After |
|---|---|---|---|
| Outer `D:\SquadChat` | `feat/agent-ui` | `9af3df9f0afc1a23c3e01d2aa105dfa12dc40e4e` | `9af3df9f0afc1a23c3e01d2aa105dfa12dc40e4e` |
| Nested `D:\SquadChat\Squad-Backend` | `feat/agent-schema-pr` | `42bf216361c1ded525c548508ce6de805e48f201` | `42bf216361c1ded525c548508ce6de805e48f201` |

- **Unstaged and uncommitted:** Confirmed; no `git add`, `git commit`, `git push`, `git reset`, `git clean`, `checkout`, `stash`, `rebase`, or `amend` was performed.
- **No runtime wiring or live calls:** Confirmed; no chat endpoint, frontend gateway, `ChatProcessingService` route invocation, live Supabase/DB, Redis, or external LLM provider was connected or called.
