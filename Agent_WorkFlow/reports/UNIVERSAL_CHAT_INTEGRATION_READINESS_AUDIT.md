# Universal Chat Integration Readiness Audit

## 1. Executive verdict

**NOT READY for shared frontend gateway integration or user-facing processing.**

The local `ChatProcessingService` is a useful, tested seam over the existing `AgentServicePipeline`, but no normal message path calls it. Before connecting the shared frontend service, the project needs a verified authentication and squad-membership boundary, a resolved agent-default contract, durable processing/result idempotency, and an authoritative persistence path. Existing database/RLS and Realtime deployment state cannot be verified from this read-only audit.

Facts below describe repository source and recorded local tests. Recommendations and unverified deployment assumptions are labeled separately.

## 2. Repository state and preservation

### Before this audit

Outer repository: `D:\SquadChat`

- Branch: `feat/agent-ui`
- HEAD: `0deb05fa989d1fb507ca845f8a1f8e0f4955d0a2`
- `git status --short --branch`:

  ```text
  ## feat/agent-ui...origin/feat/agent-ui
   M package-lock.json
   M package.json
  ?? Squad-Backend/
  ?? tests/agentUi.test.js
  ?? tests/scratch_test.js
  ```

- No staged changes. The two modified package files and the untracked frontend tests were pre-existing.

Nested repository: `D:\SquadChat\Squad-Backend`

- Branch: `feat/agent-schema-pr`
- HEAD: `42bf216361c1ded525c548508ce6de805e48f201`
- `git status --short --branch`:

  ```text
  ## feat/agent-schema-pr...origin/feat/agent-schema-pr
  ?? Agent_WorkFlow/reports/
  ?? app/schemas/chat_processing.py
  ?? app/services/chat_processing_service.py
  ?? tests/test_chat_processing_service.py
  ```

- No staged or tracked-modified files. The pre-existing untracked reports are `Agent_WorkFlow/reports/SQUADCHAT_CHAT_ROUTER_PIPELINE_SUPABASE_AUDIT.md` and `Agent_WorkFlow/reports/UNIVERSAL_CHAT_PROCESSING_CODE_REVIEW.md`. The three untracked processing-boundary files are the current hardening implementation and tests.
- The local worker safety fix is in commit `42bf216` (`feat(worker): add isolated local scenario runner`); worker source and its tests are not modified in the worktree.

Relevant history inspected: outer `0deb05f` (squad settings) and `1fdbf0e` (agent-runs UI); nested `42bf216` (local worker) and `8a2954b` (proposed agent-layer migrations/RLS tests). No Git state was changed.

### After this audit

The outer and nested branch, HEAD, staged state, and pre-existing modified/untracked paths are unchanged. The only addition is this requested report at `Agent_WorkFlow/reports/UNIVERSAL_CHAT_INTEGRATION_READINESS_AUDIT.md`, inside the already-untracked reports directory. No source, test, configuration, migration, or Git metadata was changed.

## 3. Current end-to-end message flow

```text
AccidentDetectionChat.handleSendMessage
  -> optimistic chatStore.addMessage
  -> apiService.messages.sendMessage
  -> browser Supabase client inserts public.messages
  -> squad-filtered Supabase Realtime
  -> SyncManager / chatStore.handleScopedMessageDelta
  -> chat UI renders a human or agent message

Offline SEND_MESSAGE:
  localStorage queue -> SyncManager.executeAction
  -> apiService.messages.sendMessage -> browser Supabase insert

Separate, not connected to the above:
  local fixture / CLI -> AgentServicePipeline.process_turn
  -> PolicyEngine -> existing agent -> LLMClient -> caller result

ChatProcessingService:
  injectable service + fixture tests; no FastAPI route or normal-chat caller found
```

### Answers about the existing chat path

1. **Common frontend send function:** `apiService.messages.sendMessage` is the shared persistence method. The current composer and forwarded-message handler call it; queued offline sends replay through it.
2. **Persistence/backend behavior:** it directly inserts into Supabase `messages`; it does not call the FastAPI message route or processing service. The existing FastAPI `send_message` route is also insert-only and is not called by the frontend.
3. **Best single integration boundary:** keep `apiService.messages.sendMessage` as the frontend facade, but have it call an authenticated backend message endpoint. Evolve the existing FastAPI `POST /api/v1/squads/{squad_id}/messages` route into the authoritative persist-and-process boundary, rather than adding routing logic to React screens or leaving a parallel direct-insert path.
4. **Avoiding screen-specific routing:** perform processing behind that shared frontend method and backend route. Normal sends, forwarding, retries, and future chat screens should use the same path.
5. **Current duplicates/retries:** the UI generates an ID before optimistic insertion and reuses it in the offline queue payload. `chatStore.addMessage` and Realtime handling suppress duplicate local IDs. Supabase `messages.id` is a primary key, but frontend insertion is a plain `.insert()`, not an idempotent upsert or “return existing result” operation. A repeated insert can therefore return a conflict/error. The offline queue is localStorage-backed and replays sequentially; failed replay items remain queued. `queueAction` executes immediately instead of persisting an item when its own `isOnline` flag is true, so a network error while the browser still reports online is not guaranteed to become a durable queued retry. Forwarding calls the shared send method but ignores its returned error and does not enqueue a retry in that handler.
6. **Human versus agent display:** persisted rows carry `is_agent`, `agent_id`, and `agent_type`; the store maps these to `isAgent`, `agentId`, and `agentType`. The chat renderer uses `msg.isAgent` to select `AgentMessageBubble`; otherwise it renders a standard human message.

### Evidence for the current flow

| Area | Source and implementation | Finding |
|---|---|---|
| Normal send and optimistic state | [`AccidentDetectionChat.jsx`](../../../src/components/AccidentDetectionChat.jsx#L448), `handleSendMessage` | Adds a local message, then uses the shared `apiService.messages.sendMessage`; offline and error handling enqueue `SEND_MESSAGE`. No pipeline call. |
| Forwarded send | [`AccidentDetectionChat.jsx`](../../../src/components/AccidentDetectionChat.jsx#L638), `handleForwardMessage` | Creates a new message ID per destination and calls the same frontend send method; does not process a returned error. |
| Message insert | [`apiService.js`](../../../src/data/apiService.js#L867), `messages.sendMessage` | Authenticates a browser session, uses `authUser.id` as `sender_id`, and inserts directly into `messages`. It returns a mapped message or Supabase error. |
| Offline retry | [`syncManager.js`](../../../src/data/syncManager.js#L303), `queueAction`, `flushQueue`, `executeAction` | Stores offline actions in localStorage; flush retries the action through `apiService.messages.sendMessage`. |
| Local duplicate prevention | [`chatStore.js`](../../../src/data/chatStore.js#L291), `addMessage` | Suppresses an already-present local message ID; this is not durable request idempotency. |
| Realtime subscription | [`syncManager.js`](../../../src/data/syncManager.js#L67), `reconcileSquadSubscriptions`; [`apiService.js`](../../../src/data/apiService.js#L1198), `subscribeToSquadScope` | Creates a `messages` subscription filtered by `squad_id` for squads in the authenticated user's local chat store. |
| Realtime event mapping | [`chatStore.js`](../../../src/data/chatStore.js#L1157), `handleScopedMessageDelta` | Checks local membership, maps agent metadata, and ignores an INSERT whose ID is already in the chat store. |
| Message history and agent UI | [`apiService.js`](../../../src/data/apiService.js#L819), `getMessages`; [`AccidentDetectionChat.jsx`](../../../src/components/AccidentDetectionChat.jsx#L1895) | Loads message rows and renders `isAgent` rows with `AgentMessageBubble`. |
| Existing backend message route | [`messages.py`](../../app/api/v1/messages.py#L9), `get_messages` / L25 `send_message` | FastAPI message POST calls `messages_repo.create` and returns the inserted row; it does not call `ChatProcessingService` or `AgentServicePipeline`. |
| App route registration | [`__init__.py`](../../app/api/v1/__init__.py#L1), `api_v1_router` | Registers the existing message router under `/api/v1`; no processing-service route is registered. |

## 4. Authentication and membership contract

### Facts from source

- The frontend `requireAuthenticatedSession` obtains a Supabase session and access token. The frontend message service uses the authenticated session user ID for `sender_id`; this protects against a caller-supplied sender ID in that particular browser insert path.
- No reusable FastAPI bearer/JWT/current-user dependency or authenticated principal was found in the backend app.
- `app/api/v1/messages.py::send_message` has no authentication dependency. `MessageCreate` allows `sender_id`, `sender_type`, `is_agent`, `agent_id`, and full `reply_to` data. The route overwrites `squad_id` from the URL but otherwise passes request data to `messages_repo.create`.
- Other backend routes similarly accept user IDs as query/body values. `app/api/v1/auth.py` manages profile/preferences/presence; its presence is not caller authentication.
- `app/db/session.py::get_supabase` builds a global Supabase client from `settings.active_supabase_key`; `app/config.py` selects the service-role key when configured. This is a database client, not proof of the caller's identity. A service-role client must not be assumed to enforce caller membership through RLS.
- `SquadsRepository.list_for_user` accepts a supplied `user_id`; `get_members` accepts a supplied `squad_id`. They are data-access methods, not authentication/authorization checks.
- Proposed migration 013 defines `is_squad_member`/`is_squad_admin` using `auth.uid()`, but it is under `proposed_migrations`, not the regular `migrations` directory. Whether it is deployed is unverified. Calling it from a service-role context would not establish the end-user principal.

### Required endpoint contract — recommendation

1. The frontend sends the Supabase session access token as a bearer token. A FastAPI dependency verifies the token with the configured Supabase Auth trust material/service and derives the user UUID from the verified subject (`sub`); no body/query `sender_id` is trusted.
2. Treat the path `squad_id` as the requested scope, load the squad server-side, and require a `squad_members` row for `(squad_id, authenticated_user_id)` before reading context, processing, or persisting. Apply the server-resolved role/governance checks where required (including `adminOnlyMessaging`).
3. Derive sender display name and role from trusted profile/membership storage. Construct the internal `ChatProcessingRequest` with that identity; do not accept client agent IDs, history, reply contents, or role as authority.
4. Resolve reply target and recent messages from trusted storage scoped to that same squad. Reject missing/cross-squad reply references.
5. Use a user-scoped database context or an explicit server-side membership check when using a service-role client. Do not treat the current global client as caller authentication.
6. Verify and tighten the effective RLS policies before changing the frontend path. Source migration 002 defines broad `USING (true)` / `WITH CHECK (true)` message policies, and migration 001 contains similarly broad squad/member policies. The files' comments claim migrations were applied, but no live policy state was queried. Proposed membership helpers do not prove deployed enforcement. Direct browser inserts must no longer bypass the authoritative processing boundary.

**Auth/membership is a P1 blocker.** No existing security dependency can safely be reused as-is; an explicit auth dependency and membership contract must be added or located before exposing processing.

## 5. Group configuration and agent identity

### Source of active configuration

- `squads.permanent_agent_ids` is the configured permanent pool. Frontend creation passes selected IDs; frontend pool edits update this column.
- `squad_agent_settings` is intended to provide per-agent enabled/chattiness/limits. Frontend reads/writes it; its schema and membership policies are in proposed migration 014. No backend repository currently loads this table into the processing service's expected `agent_settings` value.
- The hardened `GroupAgentConfigResolver` validates IDs against the injected `pipeline.agents` registry and builds a fresh agent/settings payload on every service call. Client request models reject extra fields and do not accept agent configuration.
- `ChatProcessingService` receives group configuration through an injected repository protocol. No concrete production repository/composition root is connected to this service.

### IDs and actual behavior

- The actual `AgentServicePipeline` registry contains `tech-lead`, `qa-agent`, and `product-mgr`.
- Frontend `ALL_AGENTS` also displays templates including `backend-eng`, `security-agent`, and `database-arch`. `CreateSquadModal` defaults the selected pool to `[]` but offers IDs beyond the backend registry; `ManageAgentPoolModal` also offers all templates. Its live orchestration settings list is limited to the three supported IDs.
- Backend `SquadCreate` defaults to `["backend-eng", "qa-agent"]`. `SquadsRepository.create` repeats that default, and its `or` fallback also converts an explicit empty list into that default when invoked through the backend repository.
- The resolver rejects unsupported IDs with `unsupported_agent_configuration`; it does not alias them. A mixed supported/unsupported pool is rejected as a whole, so `["backend-eng", "qa-agent"]` does not partially route to QA.
- Missing/empty pool configuration resolves to no agents. The service still invokes the pipeline once with `agents=[]`; the current result is completed silence with the original squad/message IDs. It does not invent default agents.
- UI settings allow `chattiness="proactive"`, while the resolver explicitly returns `unsupported_group_configuration` because no pipeline mapping exists. This is another config contract mismatch.

### Decision required

`backend-eng` remains unresolved. The project owner must decide whether to implement/register a true `backend-eng` Agent_WorkFlow specialist or change backend defaults to a product-approved supported pool. Do not alias it to `tech-lead` or another specialist without an explicit decision. Also decide whether `proactive` needs defined router semantics or should be removed/blocked in configuration UI. Frontend and backend group defaults currently can disagree.

## 6. Current processing boundary contract

### What is implemented

- `ChatProcessingRequest` accepts message ID, squad ID, sender ID/name/role, text, timestamp, and an opaque `reply_to_message_id`; unknown top-level fields are forbidden. Its docstring explicitly requires a future HTTP boundary to derive identity/role from authentication and trusted membership/profile data.
- Recent messages and reply details are not request fields. `ConversationContextRepository.get_context` is injected; the service validates the returned objects, same-squad history, exclusion of the current message from history, and exact reply-ID correlation.
- `GroupConfigurationRepository.get_group_config(squad_id)` is called per service request. There is no group cache. Unsupported/malformed configuration gets a stable error before pipeline invocation.
- On a valid group/context, `ChatProcessingService.process` builds the existing pipeline input and invokes `process_turn(payload, write_to_io=False)` exactly once. It preserves `message_id` and `squad_id` in input and result.
- Required pipeline result fields and reply/decision fields are validated. Malformed results become `invalid_pipeline_result`. Exceptions return stable public error codes; handlers log IDs and exception type rather than raw exception text.
- Public results expose processing/routing status, correlation IDs, selected agent IDs, classification, reply metadata/text, silence state, and stable error code. Decision reasons, prompts, credentials, and raw provider exceptions are not returned.
- Empty agent pool invokes the pipeline and returns completed silence. Unsupported `backend-eng` fails before the pipeline call. A `pass` is normalized to `routing_status="passed"`, no replies, and `silenced=true`.
- The service has no persistence or durable result store. It deliberately disables the pipeline writer. The local worker separately pins `FakeEmbedder`, fake-only LLM fallback, and `SupabaseWriter(dry_run=True, allow_write=False)` behind `--run-local`; its regression tests cover no live fallback and no writes. This safety fix is preserved.

### What remains unconnected or assumed

- The request model still contains sender identity/display fields. The service validates shape, not whether `sender_id` belongs to the authenticated caller.
- The injected group/context protocols have fixture implementations in tests but no production storage adapters. Squad membership, current-message persistence, and input message existence are not checked by `ChatProcessingService`.
- No FastAPI endpoint imports or constructs `ChatProcessingService`; repository search found references only in its module and focused tests.
- No result, silent/pass status, or reply is persisted by this service. A returned `ChatProcessingResult` alone will not create a message for Realtime/UI.
- The pipeline/provider configuration for a future endpoint must be explicit. The worker's fake-only setting is local-only; normal `LLMClient` selection may use environment-configured providers.

### Error contract observed

Stable error codes include `group_configuration_error`, `group_not_found`, `invalid_group_configuration`, `unsupported_agent_configuration`, `unsupported_group_configuration`, `invalid_conversation_context`, `conversation_context_error`, `pipeline_error`, and `invalid_pipeline_result`. The output is correlated to the input on service-generated failures. No raw exception text is returned.

## 7. Durable idempotency and message lifecycle

### Implemented today

- Frontend IDs are reused for an offline queue retry, but a repeated Supabase insert does not return the existing message/result.
- `BoundedDedupeCache` keys by `(squad_id, message_id)` but is process-local, bounded (10,000 entries), and TTL-based (one hour by default). `PolicyEngine.decide` marks a message before rules/embedding/agent execution. A duplicate becomes a silent duplicate decision; it does not return the prior public result. A failure after that mark can be suppressed by a same-process retry.
- `SupabaseWriter` derives a deterministic reply message ID from `agent_id` and trigger message ID and uses `on_conflict=id` when it is explicitly enabled. The ID derivation omits `squad_id`; the global `messages.id` primary key therefore depends on globally unique message IDs. This writer is not called by `ChatProcessingService`, which uses `write_to_io=False`, and its REST write is not transactional with a processing result.
- Proposed `agent_runs` has one required `agent_id` per run and no unique `(squad_id, trigger_message_id)` claim/result constraint. It is not a turn-level idempotency/result record and cannot represent a no-agent/empty-pool turn by itself.
- No durable PostgreSQL/Redis claim or result mechanism was found.

### Recommended lifecycle — not implemented

Use the durable key **`(squad_id, message_id)`** for a turn-level processing record. A dedicated row/table or an explicitly designed existing-table extension should enforce a unique constraint on that key and retain only safe status/result metadata.

1. **First request:** authenticate and authorize membership; atomically persist/recognize the user message and create a processing claim for the composite key. Store a processing status, attempt number, lease expiry, and fencing/version token.
2. **Duplicate while processing:** do not invoke the pipeline again. Return an explicit in-progress response or join/wait for the existing operation.
3. **Duplicate after completion:** return the stored safe public result and existing reply/message IDs; do not route or generate again.
4. **Retryable failure:** persist a retryable failure and stable error code. Permit a later claim after policy/backoff or lease expiry. Do not let the in-memory cache permanently suppress the retry; clear/refactor its entry for a retry or make durable completion state authoritative.
5. **Restart/concurrency:** use a database uniqueness constraint and atomic conditional claim/row lock so multiple processes cannot own the same active key. Expire/recover abandoned claims with a lease; use a fencing token so a late worker cannot overwrite a newer attempt.
6. **Final persistence:** save safe completed status/result and agent reply rows under deterministic/unique IDs, ideally in one transaction/RPC. The durable uniqueness boundary must prevent two committed agent replies for the same turn/agent. A crash may require re-running generation, but it must not create a second persisted reply.
7. **Frontend result:** return the same stored result for completed duplicates. Persisted replies flow through the existing `messages` Realtime subscription. If status/silence must update asynchronously, expose a squad-scoped processing-status read/Realtime path; do not overload per-agent `agent_runs` as the only turn result.

This is a proposal only. No queue, Redis, migration, lock, or durable idempotency was implemented or tested here.

## 8. Persistence and Realtime contract

- `public.messages` is the existing user-message store and the natural store for visible agent replies. Migration 002 defines text `id` as the primary key, `squad_id`, `sender_id`, `sender_name`, `text`, `is_agent`, `agent_id`, `agent_type`, and related fields. Migration 009 adds `reply_to`, forwarded/read/delivery/deletion metadata.
- `SupabaseWriter.build_message_row` already shapes a reply with `is_agent=true`, `agent_id`, `agent_type`, deterministic ID, and `reply_to`; the UI maps and renders those fields. This is reusable row-shape evidence, not a connected write path for the service.
- Migration 004 adds `messages` to the Realtime publication. The frontend loads history through `getMessages` and receives squad-filtered deltas through `subscribeToSquadScope`; the store performs local membership and duplicate-ID checks. Live publication, RLS, and delivery are unverified.
- `agent_runs` is read by `getActiveRuns` and `subscribeToAgentRuns` for queued/thinking indicators. No pipeline/service writer for `agent_runs` was found. Its table is in proposed migration 015 and its Realtime publication is in proposed migration 020; deployment is unverified.
- `agent_runs` can be a per-agent progress surface if deployed and secured, but its non-null agent requirement and per-agent shape do not represent turn-level completion, empty-pool silence, or the canonical public result.
- No existing table safely stores the complete processing lifecycle/result. `messages` can represent replies, not the turn's pass/silence/error result. Use a separate turn-level processing record or an explicitly approved schema design.
- Before implementation, verify applied schema, `messages` constraints/columns, effective RLS (including old permissive policies), agent-run/settings migration status, and exact Realtime publication/policies. No live Supabase state was queried.

## 9. Recommended universal flow

```text
Any chat/group screen
  -> shared apiService.messages.sendMessage (preserve stable client message ID)
  -> authenticated existing FastAPI POST /api/v1/squads/{squad_id}/messages
  -> verify JWT; derive user identity; check squad membership/role
  -> persist/claim (squad_id, message_id); resolve stored group config,
     recent context, and reply target
  -> existing ChatProcessingService.process
  -> existing AgentServicePipeline (rules + embedding + existing agents/LLM)
  -> persist safe turn result and agent reply message rows idempotently
  -> return stored result; existing squad Realtime updates the chat UI
```

This reuses the current shared frontend facade, FastAPI messages router, hardened processing service, existing pipeline/agents/provider adapter, `messages` row contract, and squad-scoped Realtime/UI mapping. The authentication dependency, membership checks, concrete config/context repositories, durable claim/result storage, endpoint orchestration, safe reply persistence, and frontend-to-FastAPI call are missing. Do not add processing logic to `AccidentDetectionChat` or special-case a chat screen.

## 10. Small, independently testable implementation sequence

1. **Resolve configuration semantics:** product decision for `backend-eng`, backend empty-list fallback, unsupported frontend agent templates, and `proactive` chattiness. Add contract tests after the decision; do not alias IDs implicitly.
2. **Establish server auth and authorization:** add/identify the FastAPI bearer-token verifier and authenticated-principal dependency; test invalid/expired tokens, membership/non-membership, role/governance, and client-supplied identity rejection. Audit/repair effective RLS before allowing a new gateway.
3. **Implement trusted repositories:** load squad configuration/settings and same-squad recent/reply context from injected server storage. Test config isolation, malformed/cross-squad references, and no client context override.
4. **Design durable claim/result persistence:** add a composite unique key and atomic claim/lease/retry lifecycle; test duplicate in-progress/completed requests, concurrent claim, failure retry, restart recovery, and duplicate reply prevention with local DB doubles or a local test database.
5. **Evolve the existing FastAPI message POST:** use the auth/membership/repository contracts, invoke `ChatProcessingService` once, persist message/replies/result, and test with fake embedder/LLM and injected repositories. Keep the local worker fake-only and dry-run.
6. **Connect the shared frontend facade:** change `apiService.messages.sendMessage` to call the backend boundary using the Supabase access token; preserve optimistic IDs and queue retry IDs; define response handling for duplicate/in-progress/completed states. Ensure normal sends, forwarding, and retry paths share it and cannot bypass processing through direct inserts.
7. **Validate Realtime/UI and deployment separately:** test user and agent message rendering plus status/silence handling; verify deployed migration/RLS/publication state in an approved non-production environment before any live integration.

## 11. Blockers and decisions required

| Priority | Blocker / decision | Why it blocks integration |
|---|---|---|
| P1 | No FastAPI caller authentication dependency or membership authorization | Existing route accepts spoofable identity/message fields; the service-role database client is not a user principal. |
| P1 | Current source migrations define broad RLS policies; effective deployed policy unknown | Direct frontend writes could bypass the future shared processing route unless the actual policies are verified and restricted. |
| P1 | No durable idempotency/result lifecycle | Offline retries, duplicate requests, process restarts, and concurrent workers can be misreported or create duplicate work/replies. |
| P1 | `backend-eng` is a backend group default but is not a pipeline agent | Newly created backend-default groups fail resolution; the owner must decide whether to implement it or approve another default. |
| P1 | No endpoint, concrete config/context adapters, or persistence for service results | The local service is not yet a runtime integration. |
| P2 | Frontend offers unsupported agent templates; resolver rejects mixed pools | An unsupported ID can block an otherwise supported pool. |
| P2 | UI permits `proactive`, resolver rejects it | Stored configuration can make a group fail processing. |
| P2 | `agent_runs` and `squad_agent_settings` schemas/publications are proposed only | UI read/write paths depend on deployment that cannot be confirmed statically; `agent_runs` is not a turn-result store. |
| P2 | Current message POST schema accepts agent flags and reply payload from clients | Must be narrowed/overridden at the authoritative authenticated boundary. |

## 12. Evidence index

| Claim | File/function and evidence location |
|---|---|
| Shared normal/forwarded send handlers | [`AccidentDetectionChat.jsx`](../../../src/components/AccidentDetectionChat.jsx#L448) `handleSendMessage`; same file `handleForwardMessage` at L638 |
| Browser persistence and sender assignment | [`apiService.js`](../../../src/data/apiService.js#L867) `messages.sendMessage` |
| Offline retry semantics | [`syncManager.js`](../../../src/data/syncManager.js#L303) `queueAction`; L323 `flushQueue`; L360 `executeAction` |
| Optimistic duplicate suppression and Realtime mapping | [`chatStore.js`](../../../src/data/chatStore.js#L291) `addMessage`; L1157 `handleScopedMessageDelta` |
| Squad-scoped Realtime | [`syncManager.js`](../../../src/data/syncManager.js#L67) `reconcileSquadSubscriptions`; [`apiService.js`](../../../src/data/apiService.js#L1198) `subscribeToSquadScope` |
| Agent UI distinction | [`AccidentDetectionChat.jsx`](../../../src/components/AccidentDetectionChat.jsx#L1895); [`AgentMessageBubble.jsx`](../../../src/components/AgentMessageBubble.jsx#L1) `resolveAgentMessageMeta` |
| Backend message route and permissive request schema | [`messages.py`](../../app/api/v1/messages.py#L9) `get_messages` / L25 `send_message`; [`message.py`](../../app/schemas/message.py#L12) `MessageCreate` |
| Backend auth/profile routes | [`auth.py`](../../app/api/v1/auth.py#L1); no current-user dependency found |
| Global Supabase client key selection | [`session.py`](../../app/db/session.py#L4) `get_supabase`; [`config.py`](../../app/config.py#L23) `active_supabase_key` |
| Group defaults and persistence | [`squad.py`](../../app/schemas/squad.py#L19) `SquadCreate`; [`squads_repo.py`](../../app/db/repositories/squads_repo.py#L79) `create`; [`apiService.js`](../../../src/data/apiService.js#L547) `createSquad`; [`chatStore.js`](../../../src/data/chatStore.js#L731) `createSquad` |
| Frontend agent templates/settings | [`agentRegistry.js`](../../../src/data/agentRegistry.js#L278) `ALL_AGENTS`; [`CreateSquadModal.jsx`](../../../src/components/CreateSquadModal.jsx#L14); [`ManageAgentPoolModal.jsx`](../../../src/components/ManageAgentPoolModal.jsx#L6) |
| Supported pipeline agent registry | [`main.py`](../main.py#L38) `build_default_agents`; [`techlead.py`](../agents/techlead.py#L1), [`qa.py`](../agents/qa.py#L1), [`product.py`](../agents/product.py#L1) |
| Group resolver and per-request service | [`chat_processing_service.py`](../../app/services/chat_processing_service.py#L94) `GroupAgentConfigResolver`; L203 `ChatProcessingService`; L222 `process`; L287 `_normalize_context`; L351 `_normalize_result` |
| Request/result contract | [`chat_processing.py`](../../app/schemas/chat_processing.py#L12) `ReplyReference`; L65 `ChatProcessingRequest`; L91 `ChatProcessingReply`; L100 `ChatProcessingResult` |
| Existing rules/embedding/agent pipeline | [`main.py`](../main.py#L53) `AgentServicePipeline`; L90 `process_turn`; [`policy.py`](../orchestrator/policy.py#L122) `PolicyEngine`; [`base.py`](../agents/base.py#L109) `BaseAgent.respond`; [`client.py`](../llm/client.py#L58) `LLMClient` |
| Process-local dedupe | [`cooldown.py`](../orchestrator/cooldown.py#L109) `BoundedDedupeCache`; [`policy.py`](../orchestrator/policy.py#L191) `check_and_mark` use |
| Reply row and writer behavior | [`supabase_writer.py`](../io/supabase_writer.py#L56) `make_deterministic_message_id`; L67 `build_message_row`; L108 `SupabaseWriter`; L130 `write_reply` |
| Listener is a poller, not connected processing runtime | [`supabase_listener.py`](../io/supabase_listener.py#L67) `SupabaseListener`; L104 `poll_once`; no application composition/call site found |
| Local worker fake/dry-run safety | [`worker.py`](../worker.py#L25) `AgentServiceWorker`; L36 `build_local_worker`; L54 `main`; [`test_worker.py`](../tests/test_worker.py#L53) fixture/dry-run tests |
| Local boundary behavior and regression tests | [`test_chat_processing_service.py`](../../tests/test_chat_processing_service.py#L170) duplicate behavior; L330 empty pool; L371 unsupported ID; L385 backend default |
| Base message schema and RLS | [`002_create_messages_table.sql`](../../migrations/002_create_messages_table.sql#L5); L25–39 policies |
| Message Realtime publication/metadata | [`004_enable_realtime_for_messages.sql`](../../migrations/004_enable_realtime_for_messages.sql#L1); [`009_add_messaging_features_and_rpc_functions.sql`](../../migrations/009_add_messaging_features_and_rpc_functions.sql#L5) |
| Proposed membership helper/settings/run schemas | [`013_create_rls_helper_functions.sql`](../../proposed_migrations/013_create_rls_helper_functions.sql#L40); [`014_create_squad_agent_settings.sql`](../../proposed_migrations/014_create_squad_agent_settings.sql#L27); [`015_create_agent_runs.sql`](../../proposed_migrations/015_create_agent_runs.sql#L27); [`020_enable_realtime_for_agent_tables.sql`](../../proposed_migrations/020_enable_realtime_for_agent_tables.sql#L1) |
| UI agent-run read/realtime | [`apiService.js`](../../../src/data/apiService.js#L1282) `getActiveRuns`; L1307 `subscribeToAgentRuns`; [`AccidentDetectionChat.jsx`](../../../src/components/AccidentDetectionChat.jsx#L276) |

## 13. Checks, test results, and what was not verified

### This audit

- Static source/report inspection and read-only Git status/log checks only.
- No test command was run in this audit.
- No service was started. No migration was applied. No live Supabase, database, Redis, or external LLM/provider was contacted.

### Previously recorded local hardening tests

These are historical results from the existing code-review report, not rerun for this audit:

| Working directory | Exact command | Recorded result |
|---|---|---|
| `D:\SquadChat\Squad-Backend` | `.\Agent_WorkFlow\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests\test_chat_processing_service.py -q` | 23 passed in 0.35s |
| `D:\SquadChat\Squad-Backend\Agent_WorkFlow` | `.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests\test_worker.py -q` | 4 passed in 0.23s |

The earlier router audit also records a local real-ONNX inference test passing, with a warm-p50 threshold below 50 ms; it did not record the exact measured p50. The previously stated p50 6–9 ms is not verified by this audit.

### Not verified

- Live Supabase connectivity, actual deployed schema/migration history, effective RLS policies, membership behavior, or Realtime publication/delivery.
- Any production FastAPI auth configuration, caller token verification, external API gateway, edge function, or deployment behavior outside repository source.
- A production `ChatProcessingService` repository/composition root or any normal-chat-to-pipeline execution.
- Current end-to-end latency or current exact ONNX p50.
- Durable idempotency, process-restart recovery, cross-process claim behavior, final result persistence, or duplicate agent-reply behavior.
- Whether proposed migrations 013–020 have been applied elsewhere.

No source or test files, configuration, migrations, Git index/history, or live data were changed.
