# Stage 3.1: Durable Workflow Processing State — Revised Design & Migration Proposal

**Status:** **PROPOSED — AWAITING OWNER APPROVAL**  
*(Strictly proposal/review work. No migration created or applied; no production code, frontend behavior, Supabase data, LLM providers, or Git state modified.)*

---

## Review Checklist (Addressing Previous Review Findings)

| Review Item | How Addressed in This Revision |
|---|---|
| **1. Preserve existing message semantics** | `workflow_status` defaults to `'completed'` (not `'pending'`); historical rows backfill to `'completed'` before enabling claiming; only `claim_message_workflow` sets `'processing'` on newly claimed user messages. |
| **2. Fence all workflow-owned writes** | Added `persist_agent_reply_fenced` RPC that locks the trigger row (`FOR UPDATE`) and verifies `workflow_status = 'processing' AND workflow_claim_token = p_claim_token` before inserting any agent reply, plus `renew_message_workflow_lease` for stale-worker detection. Explicitly notes that DB writes are fully fenced while un-cancellable in-flight external LLM HTTP calls can still incur duplicate provider cost. |
| **3. Harden RPC security contract** | `SECURITY DEFINER` with `SET search_path = pg_catalog, public`, fully qualified `public.messages` references, `REVOKE ALL ... FROM PUBLIC, anon, authenticated`, `GRANT EXECUTE ... TO service_role`, server-generated `p_claim_token`, strict input/transition checks, and mandatory endpoint auth/membership checks before any RPC call. |
| **4. Retry & error classification** | Classified errors into `transient` (retryable up to 5 attempts), `permanent` (non-retryable), and `configuration` (non-retryable until config is fixed). |
| **5. API & frontend behavior** | Specified `HTTP 202` with `processing_status: "processing"` for in-flight duplicates, offline queue removal on `processing`/`completed`, deliberate user-triggered retry with stable `id`, and non-retryable UI state for configuration errors. |
| **6. Rollback & operational recovery** | Documented partial-deploy/permission-error handling, feature-flag disablement, non-lossless backfill/status caveats, SQL recovery queries for stuck rows, and secret-free observability. |

---

## 1. Revised State Machine & Allowed Transitions

`public.messages` tracks per-message workflow state via:
- `workflow_status`: `'pending' | 'processing' | 'completed' | 'failed'` (default `'completed'`)
- `workflow_retryable`: `BOOLEAN NOT NULL DEFAULT false`
- `workflow_error_class`: `NULL | 'transient' | 'permanent' | 'configuration'`
- `workflow_error_code`: `TEXT`
- `workflow_claim_token`: `UUID`
- `workflow_lease_until`: `TIMESTAMPTZ`
- `workflow_attempts`: `INTEGER NOT NULL DEFAULT 0`

### Allowed Transitions

1. **Ordinary message insert (historical backfill, agent replies, non-message types):**
   - Created directly in `completed` (`workflow_claim_token = NULL`, `workflow_lease_until = NULL`, `workflow_attempts = 0`).
2. **New user message (`type = 'message'`) via `claim_message_workflow`:**
   - `INSERT` → `processing` (`workflow_attempts = 1`, `workflow_claim_token = <server_uuid>`, `workflow_lease_until = now() + 60s`).
3. **Completion (`finish_message_workflow` with matching `p_claim_token`):**
   - `processing` → `completed` (`workflow_claim_token = NULL`, `workflow_lease_until = NULL`, `workflow_retryable = false`, `workflow_error_class = NULL`, `workflow_error_code = NULL`).
4. **Failure (`finish_message_workflow` with matching `p_claim_token`):**
   - `processing` → `failed` (`workflow_claim_token = NULL`, `workflow_lease_until = NULL`, `workflow_retryable`, `workflow_error_class`, `workflow_error_code` set).
5. **Reclaim (`claim_message_workflow` on existing row with matching `squad_id` & `sender_id` and `workflow_attempts < 5`):**
   - `pending` → `processing`
   - `failed` (only when `workflow_retryable = true`) → `processing`
   - `processing` (only when `workflow_lease_until < now()`) → `processing` (stale-lease takeover)
6. **Terminal states (no automatic reclaim):**
   - `completed`
   - `failed` with `workflow_retryable = false` (`permanent` or `configuration`)
   - `failed` / expired `processing` with `workflow_attempts >= 5`

---

## 2. Revised Schema & Migration Order

### Step-by-Step Migration Order (Zero Misclassification Window)

1. **Step 1 — Add columns with `'completed'` default:**
   Adding `workflow_status TEXT NOT NULL DEFAULT 'completed'` in PostgreSQL 11+ is a metadata-only operation that immediately marks all existing historical messages and agent replies as `'completed'`. Ordinary inserts that omit `workflow_status` also default to `'completed'`, so no old row can ever appear as pending workflow work.
2. **Step 2 — Add active-lease partial index:**
   Create `idx_messages_active_workflow_lease` (`WHERE workflow_status = 'processing'`).
3. **Step 3 — Create fenced RPCs & restrict grants:**
   Create `claim_message_workflow`, `renew_message_workflow_lease`, `persist_agent_reply_fenced`, and `finish_message_workflow`, revoke from `PUBLIC`/`anon`/`authenticated`, and grant `EXECUTE` only to `service_role`.
4. **Step 4 — Deploy backend & frontend code:**
   Only after Steps 1–3 succeed should the updated `MessagesRepository`, `messages.py`, and `apiService.js` be deployed.

### Proposed SQL (`proposed_migrations/021_add_message_processing_state.sql`)

```sql
BEGIN;

ALTER TABLE public.messages
  ADD COLUMN IF NOT EXISTS workflow_status TEXT NOT NULL DEFAULT 'completed'
    CHECK (workflow_status IN ('pending', 'processing', 'completed', 'failed')),
  ADD COLUMN IF NOT EXISTS workflow_claim_token UUID,
  ADD COLUMN IF NOT EXISTS workflow_lease_until TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS workflow_attempts INTEGER NOT NULL DEFAULT 0
    CHECK (workflow_attempts >= 0),
  ADD COLUMN IF NOT EXISTS workflow_retryable BOOLEAN NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS workflow_error_class TEXT
    CHECK (workflow_error_class IS NULL OR workflow_error_class IN ('transient', 'permanent', 'configuration')),
  ADD COLUMN IF NOT EXISTS workflow_error_code TEXT,
  ADD COLUMN IF NOT EXISTS workflow_updated_at TIMESTAMPTZ NOT NULL DEFAULT pg_catalog.timezone('utc'::text, pg_catalog.now());

CREATE INDEX IF NOT EXISTS idx_messages_active_workflow_lease
  ON public.messages (workflow_lease_until)
  WHERE workflow_status = 'processing';

COMMIT;
```

---

## 3. RPC Contracts & Security / Grant Model

### Security Rules (Mandatory)
- **Endpoint-level auth & membership remain mandatory:** `POST /api/v1/squads/{squad_id}/messages` must still execute `get_authorized_squad_context` (Bearer JWT verification + `squad_members` lookup) **before** calling any workflow RPC. The `service_role` key is never treated as proof of user identity or squad membership.
- **Server-generated claim token:** `p_claim_token` (`uuid.uuid4()`) is generated by the backend process per claim attempt; clients never supply or inspect it.
- **Hardened `SECURITY DEFINER`:** All four RPCs use `SECURITY DEFINER SET search_path = pg_catalog, public` with fully qualified `public.messages` references.
- **Least-privilege grants:**
  ```sql
  REVOKE ALL ON FUNCTION public.claim_message_workflow(...) FROM PUBLIC, anon, authenticated;
  GRANT EXECUTE ON FUNCTION public.claim_message_workflow(...) TO service_role;
  -- Same REVOKE / GRANT pattern for renew_message_workflow_lease, persist_agent_reply_fenced, finish_message_workflow
  ```

### RPC Contracts

1. **`public.claim_message_workflow(...)`**
   - Validates `p_id`, `p_squad_id`, `p_sender_id` non-empty, `p_claim_token IS NOT NULL`, `p_lease_seconds BETWEEN 5 AND 300`, `p_max_attempts BETWEEN 1 AND 5`.
   - Uses `v_now := pg_catalog.clock_timestamp()` and executes atomic `INSERT INTO public.messages (...) VALUES (...) ON CONFLICT (id) DO UPDATE ... WHERE ... RETURNING *`:
     - On `INSERT`: sets `workflow_status = 'processing'` (for `p_type = 'message'`, else `'completed'`), `workflow_claim_token = p_claim_token`, `workflow_lease_until = v_now + pg_catalog.make_interval(secs => p_lease_seconds)`, `workflow_attempts = 1`.
     - On `CONFLICT`: reclaims only when `squad_id = p_squad_id AND sender_id = p_sender_id AND workflow_attempts < p_max_attempts AND (workflow_status = 'pending' OR (workflow_status = 'failed' AND workflow_retryable = true) OR (workflow_status = 'processing' AND workflow_lease_until IS NOT NULL AND workflow_lease_until <= v_now))`.
   - Returns `(outcome, message_row)` where `outcome` is `'claimed' | 'in_flight' | 'already_completed' | 'non_retryable' | 'exhausted' | 'conflict'`.

2. **`public.renew_message_workflow_lease(p_id TEXT, p_claim_token UUID, p_lease_seconds INTEGER DEFAULT 60) RETURNS BOOLEAN`**
   - Atomically extends `workflow_lease_until = pg_catalog.clock_timestamp() + pg_catalog.make_interval(secs => p_lease_seconds)` only when:
     ```sql
     WHERE id = p_id
       AND workflow_status = 'processing'
       AND workflow_claim_token = p_claim_token
       AND workflow_lease_until IS NOT NULL
       AND workflow_lease_until > pg_catalog.clock_timestamp()
     ```
   - Cannot revive an already expired claim. Returns `true` if renewed, `false` (explicit lost-claim result) otherwise.

3. **`public.persist_agent_reply_fenced(...) RETURNS TABLE (persisted BOOLEAN, reason TEXT, reply_row JSONB)`**
   - Inside a single transaction, locks the trigger message row and verifies **both** the claim token **and** an unexpired database-side lease:
     ```sql
     SELECT 1
     FROM public.messages
     WHERE id = p_trigger_message_id
       AND squad_id = p_squad_id
       AND workflow_status = 'processing'
       AND workflow_claim_token = p_claim_token
       AND workflow_lease_until IS NOT NULL
       AND workflow_lease_until > pg_catalog.clock_timestamp()
     FOR UPDATE;
     ```
   - If `NOT FOUND`: returns `(false, 'stale_or_expired_lease', NULL)` — **refuses** to persist the reply.
   - If `FOUND`: inserts the agent reply with `workflow_status = 'completed'` and `ON CONFLICT (id) DO NOTHING` (using deterministic `p_reply_id`), then fetches and returns `(true, 'persisted_or_existing', to_jsonb(row))`.

4. **`public.finish_message_workflow(p_id TEXT, p_claim_token UUID, p_new_status TEXT, p_retryable BOOLEAN DEFAULT false, p_error_class TEXT DEFAULT NULL, p_error_code TEXT DEFAULT NULL) RETURNS BOOLEAN`**
   - Validates `p_new_status IN ('completed', 'failed')` and `p_error_class` rules (`NULL` when `'completed'`; `'transient' | 'permanent' | 'configuration'` when `'failed'`).
   - Updates `workflow_status`, clears `workflow_claim_token` and `workflow_lease_until`, and records error metadata only when:
     ```sql
     WHERE id = p_id
       AND workflow_status = 'processing'
       AND workflow_claim_token = p_claim_token
       AND workflow_lease_until IS NOT NULL
       AND workflow_lease_until > pg_catalog.clock_timestamp()
     ```
   - Returns `true` if finalized, `false` if the claim token or lease was lost/expired.

---

## 4. Lease, Renewal, Stale-Worker & Reply-Persistence Fencing

- **Lease & Renewal:** Initial lease is `60s`. For long turns (e.g. Stage 4 external LLM calls), the worker renews every `20s` (or before reply persistence if elapsed > `20s`) via `renew_message_workflow_lease`. Because renewal checks `workflow_claim_token = p_claim_token AND workflow_lease_until > pg_catalog.clock_timestamp()`, an already-expired lease **cannot** be revived. If `renew_message_workflow_lease` returns `false` (lost claim), the worker must **immediately abort** further processing, skip `persist_agent_reply_fenced` and `finish_message_workflow`, and exit cleanly.
- **Locking & Reclaim Race Analysis (Worker A lease expires; Worker B reclaims; Worker A tries to persist):**
  - **Case 1 — Worker B acquires the row lock first:** Worker B's `INSERT ... ON CONFLICT DO UPDATE` locks the trigger row, sets `workflow_claim_token = token_B` and `workflow_lease_until = clock_timestamp() + 60s`, and commits. Worker A's `SELECT ... FOR UPDATE` in `persist_agent_reply_fenced` blocks on the row lock until Worker B commits, then re-evaluates the predicate against the committed row: `workflow_claim_token = token_B != token_A` → `NOT FOUND` → Worker A is rejected (`stale_or_expired_lease`).
  - **Case 2 — Worker A acquires the row lock first (before Worker B commits):** Worker A's `SELECT ... FOR UPDATE` locks the trigger row, while Worker B's `INSERT ... ON CONFLICT DO UPDATE` waits on that row lock. Inside `persist_agent_reply_fenced`, PostgreSQL evaluates `workflow_lease_until > pg_catalog.clock_timestamp()` against the locked row. Because Worker A's lease is already expired, the predicate is `false` → `NOT FOUND` → Worker A returns `(false, 'stale_or_expired_lease', NULL)`, commits/releases the lock without inserting any reply, and Worker B then proceeds to reclaim the row.
  - **Case 3 — Worker A acquires `FOR UPDATE` just before lease expiry:** `workflow_lease_until > pg_catalog.clock_timestamp()` is `true` while Worker A holds the row lock, so Worker A inserts its deterministic reply inside the same transaction and releases the lock. Worker B's `INSERT ... ON CONFLICT DO UPDATE` then wakes up: if Worker A has not yet called `finish_message_workflow` and the lease is now expired, Worker B reclaims `processing`, and any subsequent reply insert uses `ON CONFLICT (id) DO NOTHING` so no duplicate reply row is created.
- **Explicit External-Call Limitation:** Database reply writes and final status updates are **fully fenced** by `p_claim_token` + `workflow_lease_until > pg_catalog.clock_timestamp()`. However, if Worker A already dispatched an external HTTP request to OpenRouter/Gemini/DeepSeek before its lease expired and that HTTP call cannot be cancelled mid-flight, **duplicate external provider calls and token costs** can still occur.

---

## 5. Retry & Error Classification (Max 5 Attempts)

| Class | `workflow_retryable` | Error Codes | Behavior |
|---|---|---|---|
| **Transient** | `true` | `pipeline_error`, `provider_timeout`, `provider_rate_limit`, `provider_unavailable`, `reply_persistence_error`, `unexpected_processing_error` | Reclaimable on retry up to `workflow_attempts < 5` (or expired lease). |
| **Permanent** | `false` | `invalid_pipeline_result`, `invalid_conversation_context`, `group_not_found`, `max_workflow_attempts_exceeded` | Non-retryable; terminal until data/code fix. |
| **Configuration** | `false` | `unsupported_agent_configuration`, `unsupported_group_configuration`, `invalid_group_configuration` | Non-retryable until the user/admin fixes the squad's agent configuration. |

- **Partial Reply Persistence Recovery:** `finish_message_workflow(..., 'completed')` is called **only** after all `result.replies` succeed through `persist_agent_reply_fenced`. If reply #1 persists and reply #2 fails, `finish_message_workflow(..., 'failed', retryable=true, error_class='transient', error_code='reply_persistence_error')` runs. On retry, reply #1 hits `ON CONFLICT (id) DO NOTHING` (no duplicate) and reply #2 is persisted before marking `'completed'`.

---

## 6. Backend Endpoint Response Contract

`POST /api/v1/squads/{squad_id}/messages`:
- `outcome == 'claimed'` & completed → **HTTP `200 OK`**: `processing_status: "completed"`, `routing_status: "routed" | "silenced" | "passed"`, `agent_replies: [...]`, `idempotent_replay: false`.
- `outcome == 'claimed'` & failed → **HTTP `200 OK`**: `processing_status: "failed"`, `routing_status: "error"`, `error_code`, `error_class`, `retryable: true | false`, `agent_replies: []`, `idempotent_replay: false`.
- `outcome == 'in_flight'` → **HTTP `202 Accepted`**: `processing_status: "processing"`, `routing_status: "in_progress"`, `silenced: false`, `agent_replies: []`, `idempotent_replay: true`.
- `outcome == 'already_completed'` → **HTTP `200 OK`**: `processing_status: "completed"`, `agent_replies: [...]`, `idempotent_replay: true`.
- `outcome IN ('non_retryable', 'exhausted')` → **HTTP `200 OK`**: `processing_status: "failed"`, `retryable: false`, `error_code`, `error_class`, `agent_replies: []`, `idempotent_replay: true`.
- `outcome == 'conflict'` → **HTTP `409 Conflict`**: `detail.code = "message_id_conflict"`.

---

## 7. Frontend & Offline-Queue Behavior

- **`apiService.messages.sendMessage`:** Accepts `200` and `202` (`res.ok`).
- **When `processing_status === "processing"` (`202`):** Treats user message as accepted/delivered (`error: null`), `syncManager` removes the item from the offline queue, and the UI waits for Supabase Realtime `INSERT` of agent replies (no duplicate user message created).
- **When `processing_status === "failed"`:**
  - `syncManager` removes the item from the offline queue (user message is already durably persisted; no infinite automatic retry loop).
  - UI surfaces a clear per-message status: if `retryable === true`, offers a deliberate "Retry AI reply" button that resends with the **same stable `id`**; if `error_class === "configuration"` (`retryable === false`), shows a non-retryable notice directing the admin to fix the squad's agent configuration.

---

## 8. Failure Scenarios & Operational Recovery

- **Stuck in `processing` (worker crashed):** Automatically reclaimed after `workflow_lease_until < now()` on next retry (up to 5 attempts), or inspectable via:
  ```sql
  SELECT id, squad_id, workflow_status, workflow_attempts, workflow_lease_until, workflow_error_class, workflow_error_code
  FROM public.messages
  WHERE workflow_status = 'processing' AND workflow_lease_until < now();
  ```
  (Selects IDs/status/error codes only — no `text` or secrets exposed.)
- **Re-enabling a `configuration`-failed message after squad config fix:** Admins/ops can reset `workflow_status = 'pending', workflow_retryable = false, workflow_attempts = 0` for affected `id`s if needed, or the user can send a new message.

---

## 9. Deployment & Rollback Plan

- **Deployment order:** Apply `021_add_message_processing_state.sql` first → verify RPC grants → deploy backend → deploy frontend.
- **If migration succeeds but backend deploy fails:** Old backend code ignores the new columns; ordinary inserts default to `workflow_status = 'completed'`.
- **If backend deploys but RPC grants are wrong:** Backend receives `permission denied for function claim_message_workflow` (`500`); fix by re-running the `GRANT EXECUTE ... TO service_role` statements.
- **Disabling workflow claiming safely:** Toggle an application-level feature flag (e.g. `ENABLE_WORKFLOW_PROCESSING=false`) to persist user messages with `workflow_status = 'completed'` without invoking `claim_message_workflow` or `ChatProcessingService`.
- **Rollback caveat (non-lossless):** Dropping the `workflow_*` columns and RPCs cleanly reverts the schema, **but** any recorded `workflow_attempts`, `workflow_error_code`, and `workflow_error_class` audit metadata written after deployment is permanently lost.

---

## 10. Explicit Assumptions, Unresolved Risks & Owner Decisions

1. **Assumption:** Backend always connects to Supabase/Postgres with `service_role` for `MessagesRepository` RPCs while authenticating callers via `get_authorized_squad_context`.
2. **Risk:** Un-cancellable in-flight external LLM HTTP calls after lease loss can still incur duplicate provider billing even though DB reply writes are fenced.
3. **Owner Decision Needed:** Confirm `HTTP 202` for `in_flight` duplicates and confirm whether deliberate UI retry should be shown inline on `retryable: true` failures.
