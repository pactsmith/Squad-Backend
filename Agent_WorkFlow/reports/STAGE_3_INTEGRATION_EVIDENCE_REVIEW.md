# Stage 3: Integration Evidence Review

## 1. Gate Decision

**`PARTIAL`** — Message schema compatibility, Realtime/UI mapping, deduplication, authentication/membership enforcement, at-most-once concurrent claim, and frontend test stability are all verified and passing. However, two specific at-most-once limitations exist (in-flight duplicate replay returning premature `silenced: true` and inability to resume a failed workflow on retry) that must be explicitly accepted or resolved via a processing-state/lease migration before relying on Stage 4 real-provider retries in production.

---

## 2. Actual Persisted Message Schema Findings

Inspected `migrations/002_create_messages_table.sql`, `migrations/009_add_messaging_features_and_rpc_functions.sql`, `MessagesRepository`, `app/api/v1/messages.py`, and `Agent_WorkFlow/io/supabase_writer.py`:

- **`public.messages` columns:** `id TEXT PRIMARY KEY`, `squad_id TEXT NOT NULL`, `sender_id TEXT NOT NULL`, `sender_name TEXT NOT NULL`, `role_title TEXT NOT NULL`, `text TEXT`, `type TEXT NOT NULL`, `is_agent BOOLEAN`, `agent_id TEXT`, `agent_type TEXT`, `tool_used TEXT`, `reactions JSONB`, `created_at TIMESTAMPTZ`, `reply_to JSONB`, `is_pinned BOOLEAN`, `is_starred BOOLEAN`, `forwarded BOOLEAN`, `deleted_for JSONB`, `read_by JSONB`, `delivered_to JSONB`.
- **User message persistence:** Persists `sender_id = str(auth_ctx.user_id)`, `role_title` mapped from `auth_ctx.role` (`owner` → `Squad Owner`, `admin` → `Squad Admin`, `member` → `Member`), `is_agent = False`, `agent_id = None`.
- **Agent reply persistence:** Uses deterministic `id = make_deterministic_message_id(agent_id, trigger_message_id)` (`agent-{safe_agent}-{safe_trig}`, or SHA-256 fallback capped ≤ 100 chars, compatible with `id TEXT PRIMARY KEY`), `sender_id = reply.agent_id`, `sender_name` and `role_title` from the pipeline agent profile, `is_agent = True`, `agent_id = reply.agent_id`, `agent_type = reply.mode`, and `reply_to = {"id": msg_id, "sender_id": sender_id, "sender_name": sender_name, "is_agent": False}`.
- **Mismatches:** None found between persisted columns and `MessagesRepository` / `apiService.js` / `chatStore.js` / `AgentMessageBubble.jsx`.

---

## 3. Realtime / UI Compatibility Findings

Inspected `apiService.messages.sendMessage` (`mapRow`), `store.addMessage`, `chatStore.handleScopedMessageDelta`, and `AgentMessageBubble.jsx`:

- **Shape equivalence:** HTTP response objects (`mapRow`) and Realtime `INSERT` objects (`handleScopedMessageDelta`) map to identical UI fields (`id`, `time`, `type`, `sender`, `role`, `text`, `isSelf`, `senderId`, `isAgent`, `agentId`, `agentType`, `toolUsed`, `reactions`, `replyTo`, `isPinned`, `isStarred`, `forwarded`, `readBy`, `deliveredTo`, `createdAt`).
- **Deduplication:** `store.addMessage` (`chatStore.js:434`) and `chatStore.handleScopedMessageDelta` (`chatStore.js:1476`) both check `some((m) => m.id === ...)` before appending, suppressing duplicate bubbles when both HTTP responses and Realtime `INSERT` events arrive.
- **Agent rendering:** `AgentMessageBubble.jsx` (`resolveAgentMessageMeta`) resolves `msg.agentId`, `msg.sender`, and `msg.agentType` cleanly.

---

## 4. Concurrent Duplicate Request Test Result

Tested in `tests/test_stage3_evidence_review.py` using `ThreadPoolExecutor(max_workers=2)` + `threading.Barrier(2)` against a thread-safe `FakeMessagesTable` enforcing `messages.id` uniqueness:

- **Concurrent arrival (`test_concurrent_duplicate_requests_invoke_workflow_once`):**
  - Only **1** request won `claim_or_get_user_message` and invoked `ChatProcessingService` (`len(pipe.calls) == 1`).
  - Only **1** user message row and **1** agent reply row were persisted.
  - Responses returned `{idempotent_replay: False}` and `{idempotent_replay: True}`.
- **Duplicate arriving while original is still processing (`test_duplicate_while_original_is_still_processing_returns_premature_silenced_replay`):**
  - Thread 1 held inside `process_turn`; Thread 2 hit `claim_or_get_user_message` (`newly_claimed=False`) and immediately returned HTTP `200` with `idempotent_replay: True`, `processing_status: "completed"`, `silenced: True`, `agent_replies: []` **before** Thread 1 finished and persisted the reply.
  - **Assessment:** Invocation is **at-most-once** (no double workflow execution), but in-flight duplicate callers receive a premature `silenced: true` response.

---

## 5. Workflow Exception and Persistence Failure Behavior

| Scenario | HTTP Status | `processing_status` | `routing_status` | `error_code` | User Msg Persisted | Agent Replies Persisted | Retry Behavior |
|---|---|---|---|---|---|---|---|
| `ChatProcessingService.process` raises unexpected `RuntimeError` | `500` | N/A (unhandled) | N/A | N/A | Yes | No | Retry returns `200`, `idempotent_replay: True`, `processing_status: "completed"`, `silenced: True`, `agent_replies: []` (cannot resume) |
| Pipeline raises inside `process_turn` | `200` | `"failed"` | `"error"` | `"pipeline_error"` | Yes | No | Retry returns `200`, `idempotent_replay: True`, `processing_status: "completed"`, `silenced: True` (cannot resume) |
| Pipeline returns malformed output | `200` | `"failed"` | `"error"` | `"invalid_pipeline_result"` | Yes | No | Retry returns `200`, `idempotent_replay: True`, `processing_status: "completed"`, `silenced: True` (cannot resume) |
| `create_idempotent_agent_reply` fails | `500` | N/A (unhandled) | N/A | N/A | Yes | No | Retry returns `200`, `idempotent_replay: True`, `processing_status: "completed"`, `silenced: True` (cannot resume) |
| Client times out after user msg persisted | Client timeout | (Original completes or fails server-side) | — | — | Yes | If original succeeded | Retry returns `200`, `idempotent_replay: True` with any persisted replies |
| Duplicate arrives while original in-flight | `200` | `"completed"` | `"silenced"` | `None` | Yes (by #1) | Not yet (`[]` in #2) | Premature `silenced: True`; #1 still persists reply for Realtime |

- **Frontend behavior:** On HTTP `500` or client timeout, `AccidentDetectionChat.jsx` queues `SEND_MESSAGE` into `syncManager` for retry with the same `id`. When `processing_status === "failed"` (`200`), `apiService.messages.sendMessage` returns `processingError` without queuing a duplicate user message.

---

## 6. Retry Behavior and At-Most-Once Limitations

- The current design provides **at-most-once** workflow invocation per `message_id`, **not** exactly-once completion or safe failed-workflow recovery.
- Once `public.messages` inserts `msg_id`, any subsequent retry sees `newly_claimed = False` and cannot distinguish `in_progress`, `failed`, and `completed_silenced`.

---

## 7. Focused & Full Frontend Test Results

1. **Focused Stage 3 frontend test (`node --test tests/agentUi.test.js`):**
   - **Result:** `1` test, `1` pass, `0` fail, `0` skipped; duration `4842.6154ms`; **exit code `0`**; exited naturally.
2. **Full frontend suite (`npm test` → `node --test tests/storageCleanup.test.js tests/securityAndRealtime.test.js tests/agentUi.test.js`):**
   - **Result:** `6` tests, `6` pass, `0` fail, `0` skipped; duration `38298.2074ms`; **exit code `0`**; exited naturally (no hangs or open handles).
3. **Stage 3 concurrency & failure-mode backend tests (`Squad-Backend\.venv\Scripts\python.exe -m unittest -v tests/test_stage3_evidence_review.py`):**
   - **Result:** `3` tests, `3` pass (`0.231s`); **exit code `0`**.

---

## 8. Exact Files Changed

- **Added:** `Squad-Backend/tests/test_stage3_evidence_review.py` — Deterministic concurrency, in-flight duplicate, exception, and reply-persistence-failure tests.
- **Added:** `Squad-Backend/Agent_WorkFlow/reports/STAGE_3_INTEGRATION_EVIDENCE_REVIEW.md` — This evidence review report.
- **Unchanged:** All production backend, frontend, migration, and Stage 1/2/3 source files.

---

## 9. Proposed Migration / Fix (Not Applied)

To support safe in-flight status reporting and retry recovery for failed workflows, propose a future migration (e.g., `021_add_message_processing_claims.sql`) adding:

```sql
ALTER TABLE public.messages
  ADD COLUMN IF NOT EXISTS workflow_status TEXT NOT NULL DEFAULT 'pending'
    CHECK (workflow_status IN ('pending', 'processing', 'completed', 'failed')),
  ADD COLUMN IF NOT EXISTS workflow_lease_until TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS workflow_error_code TEXT;
```

- Atomically claim or re-claim only when `workflow_status IN ('pending', 'failed')` or `workflow_lease_until < now()`.
- Return `processing_status: "processing"` (or `202 Accepted`) for in-flight duplicates rather than `silenced: true`.
- Wrap `processing_service.process` and `create_idempotent_agent_reply` in `messages.py` to mark `workflow_status = 'failed'` on unexpected errors.

---

## 10. Git Branch, HEAD, and Safety Confirmations

| Repository | Branch | HEAD Before | HEAD After |
|---|---|---|---|
| Outer `D:\SquadChat` | `feat/agent-ui` | `9af3df9f0afc1a23c3e01d2aa105dfa12dc40e4e` | `9af3df9f0afc1a23c3e01d2aa105dfa12dc40e4e` |
| Nested `D:\SquadChat\Squad-Backend` | `feat/agent-schema-pr` | `42bf216361c1ded525c548508ce6de805e48f201` | `42bf216361c1ded525c548508ce6de805e48f201` |

- **Existing user changes preserved:** Confirmed.
- **No live Supabase writes or real LLM calls:** Confirmed.
- **Unstaged and uncommitted:** Confirmed; no `git add`, `git commit`, or `git push` was performed.
