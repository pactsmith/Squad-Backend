# Stage 3: Universal Chat Router → Agentic_WorkFlow Integration Report

**Status:** **COMPLETE**

All SquadChat message sources (normal chat, forwarded messages, and offline queue/retry) now route through one universal, authenticated backend message endpoint that enforces squad membership, performs durable message-ID idempotency, resolves server-side squad configuration and context, and invokes `ChatProcessingService` → `AgentServicePipeline` (`Agent_WorkFlow`).

---

## 1. Final Universal Chat Flow

1. **Frontend callers** (`AccidentDetectionChat.jsx` normal send, `AccidentDetectionChat.jsx` forward, `syncManager.js` offline queue retry) → `apiService.messages.sendMessage`.
2. **Shared Frontend Gateway (`src/data/apiService.js`):**
   - Requires an authenticated Supabase session (`requireAuthenticatedSession()`).
   - Sends `POST ${API_BASE_URL}/squads/{squad_id}/messages` with `Authorization: Bearer <access_token>` and a stable client `id` (`msg-...`).
   - Does **not** fall back to direct `supabase.from('messages').insert(...)` if the backend fails.
3. **Backend Authentication & Membership (`app/api/v1/messages.py` → `app/security/`):**
   - `get_authorized_squad_context` verifies the Bearer token (`get_authenticated_principal`) and checks `squads_repo.get_membership(squad_id, user_id)` (`SquadMembershipAuthorizer`).
   - Rejects unauthenticated callers (`401`), non-members (`404 squad_access_denied`), and agent spoofing (`403 agent_spoofing_rejected` if `is_agent`, `sender_type == "agent"`, or `agent_id` is set).
   - Derives `sender_id` and `role_title` strictly from `AuthorizedSquadContext`.
4. **Durable Idempotency (`app/db/repositories/messages_repo.py`):**
   - `claim_or_get_user_message` inserts the user message into `public.messages` (`id TEXT PRIMARY KEY`).
   - On duplicate key (`23505`), it verifies matching `squad_id` and `sender_id` (else `409 message_id_conflict`), loads any existing agent replies for that trigger message (`list_agent_replies_for_trigger`), and returns `idempotent_replay: true` without re-invoking the workflow.
5. **Server-Side Config, Context & Workflow (`app/services/chat_processing_service.py`):**
   - `RepositoryGroupConfigAdapter` loads trusted squad `permanent_agent_ids`, `governance`, and optional `squad_agent_settings` (gracefully returning `[]` if `squad_agent_settings` is not deployed).
   - `RepositoryConversationContextAdapter` loads bounded, same-squad recent messages and any `reply_to` target from `MessagesRepository`.
   - `ChatProcessingService.process` validates the Stage 2 agent config, invokes `AgentServicePipeline.process_turn(..., write_to_io=False)` (configured with `FakeEmbedder` and `LLMClient(provider="fake", fallback_order=("fake",))` by default), and validates the output shape.
6. **Reply Persistence & Realtime Compatibility:**
   - Valid agent replies are persisted via `create_idempotent_agent_reply` with deterministic IDs from `make_deterministic_message_id(agent_id, trigger_message_id)` (`agent-{agent_id}-{trigger_message_id}`).
   - Both `store.addMessage` and `chatStore.handleScopedMessageDelta` deduplicate by `id`, preventing duplicate UI messages when HTTP responses and Supabase Realtime `INSERT` events both arrive.

---

## 2. Exact Files Changed

### Backend (`D:\SquadChat\Squad-Backend`)
- `app/db/repositories/messages_repo.py` — Added `get_by_id`, `claim_or_get_user_message`, `create_idempotent_agent_reply`, and `list_agent_replies_for_trigger`.
- `app/services/chat_processing_service.py` — Added `RepositoryGroupConfigAdapter`, `RepositoryConversationContextAdapter`, `make_deterministic_agent_reply_id`, and `build_default_chat_processing_service`.
- `app/api/v1/messages.py` — Wired `POST /squads/{squad_id}/messages` to `get_authorized_squad_context`, agent-spoofing rejection, durable claim, `ChatProcessingService`, and idempotent agent-reply persistence.
- `tests/test_universal_chat_router.py` — Added `TestClient` integration tests for auth, membership, spoofing rejection, principal derivation, durable retry idempotency, empty pools, `backend-eng` failure, and pipeline error handling.
- `tests/test_agent_configuration_contract.py` — Added end-to-end test using `RepositoryGroupConfigAdapter` + `RepositoryConversationContextAdapter` + real `AgentServicePipeline` (`FakeEmbedder` + `LLMClient(provider="fake")`).
- `Agent_WorkFlow/reports/STAGE_3_UNIVERSAL_CHAT_ROUTER_WORKFLOW_INTEGRATION_REPORT.md` — This report.

### Frontend (`D:\SquadChat`)
- `src/data/apiService.js` — Updated `apiService.messages.sendMessage` to call `POST ${API_BASE_URL}/squads/{squadId}/messages` with Bearer auth, preserve stable `id`, return mapped `data` + `agentReplies`, and never fall back to direct Supabase `messages.insert`.
- `src/components/AccidentDetectionChat.jsx` — Updated `handleSendMessage` and `handleForwardMessage` to add returned `agentReplies` into `chatStore` (deduplicated by `id` alongside Realtime).
- `tests/agentUi.test.js` — Added Stage 3 shared-gateway and offline-retry tests verifying Bearer auth, no Supabase `messages.insert` fallback on backend error, and stable `id` preservation across `syncManager.executeAction('SEND_MESSAGE', ...)`.

---

## 3. Endpoint Request/Response Contract

**Endpoint:** `POST /api/v1/squads/{squad_id}/messages` (mounted under `/api/v1`)

**Request Headers & Body:**
- `Authorization: Bearer <supabase_access_token>`
- JSON body (`MessageCreate`): `id` (optional stable client ID), `sender_name`, `text` (or `content`), `type` (default `"message"`), `reply_to`, `forwarded`.
- Rejected if `is_agent=true`, `sender_type="agent"`, or `agent_id` is provided (`403 agent_spoofing_rejected`).

**Response Envelope (`200 OK`):**
```json
{
  "data": { "...user_message..." },
  "user_message": { "...user_message..." },
  "agent_replies": [ { "...persisted_agent_message..." } ],
  "processing_status": "completed | failed",
  "routing_status": "routed | silenced | passed | error",
  "selected_agent_ids": ["tech-lead"],
  "silenced": false,
  "error_code": null,
  "idempotent_replay": false
}
```

---

## 4. Idempotency Implementation, Limitations & Migration Note

- **Implementation:** User message claim relies on `public.messages.id` (`TEXT PRIMARY KEY` from `migrations/002_create_messages_table.sql`), and agent replies use deterministic IDs (`make_deterministic_message_id(agent_id, user_message_id)`). Retries with the same `id` return `idempotent_replay: true` with existing replies and never re-invoke `ChatProcessingService`.
- **Limitation / Proposed Follow-Up Migration:** Because `public.messages` (migration 002) has no `processing_status` / `lease_expires_at` column and `proposed_migrations/015_create_agent_runs.sql` is not yet applied, claiming via `public.messages` guarantees **at-most-once** workflow invocation per `message_id`, but if a workflow fails mid-flight after the user message is inserted, a retry with the same `message_id` will not re-run the failed workflow. Adding a `message_processing_claims` table or `workflow_status`/`lease_expires_at` columns in a future migration would enable safe retry of failed workflows without duplicating user messages.

---

## 5. Tests Executed and Actual Results

1. **Universal Chat Router (`Squad-Backend\.venv\Scripts\python.exe -m unittest -v tests/test_universal_chat_router.py`):**
   - **4 passed** in `0.184s` (exit code `0`).
2. **`ChatProcessingService`, Contract & Worker Safety (`Agent_WorkFlow\.venv\Scripts\python.exe -m pytest tests/test_agent_configuration_contract.py tests/test_chat_processing_service.py Agent_WorkFlow/tests/test_worker.py`):**
   - **52 passed** in `1.27s` (exit code `0`).
3. **Stage 1 Auth/Membership (`tests/test_auth_membership.py`):**
   - **Not run** as a pytest suite because `Agent_WorkFlow\.venv` lacks `fastapi`/`supabase_auth` and `Squad-Backend\.venv` lacks `pytest`; however, `get_authenticated_principal` and `get_authorized_squad_context` were exercised directly via `FastAPI TestClient` in `tests/test_universal_chat_router.py`.
4. **Frontend Shared Gateway & UI (`node --test tests/agentUi.test.js`):**
   - **1 passed** (`Part A`, `3060.3486ms`), total `5142.2584ms`, exited naturally (exit code `0`).
5. **Diff Check:**
   - `git -C D:\SquadChat diff --check`: exit code `0`.
   - `git -C D:\SquadChat\Squad-Backend diff --check`: exit code `0`.

---

## 6. Git Branch, HEAD, and Safety Confirmations

| Repository | Branch | HEAD Before | HEAD After |
|---|---|---|---|
| Outer `D:\SquadChat` | `feat/agent-ui` | `9af3df9f0afc1a23c3e01d2aa105dfa12dc40e4e` | `9af3df9f0afc1a23c3e01d2aa105dfa12dc40e4e` |
| Nested `D:\SquadChat\Squad-Backend` | `feat/agent-schema-pr` | `42bf216361c1ded525c548508ce6de805e48f201` | `42bf216361c1ded525c548508ce6de805e48f201` |

- **Unstaged and uncommitted:** Confirmed; no `git add`, `git commit`, `git push`, `git reset`, `git clean`, `checkout`, `stash`, `rebase`, or `amend` was executed.
- **No live services or real LLM APIs:** Confirmed; all tests used local fakes/mocks and `FakeEmbedder` + `LLMClient(provider="fake")`.
