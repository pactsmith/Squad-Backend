# SquadChat Chat Router, Agent Pipeline, and Supabase Audit

- **Date:** 2026-11-26
- **Scope:** Static inspection of the normal and universal chat paths, chat/group configuration lifecycle, Agent_WorkFlow routing and execution, Supabase source integration, and safe local tests.
- **Safety:** Read-only audit. No application source, configuration, tests, migrations, or Supabase data were changed. No production Supabase or external LLM/provider was contacted. No service was started. The requested report is the only new working-tree artifact; no Git metadata, index, branch, or commit was changed.

## Executive summary

The current frontend has one chat screen mounted by `src/App.jsx`: `AccidentDetectionChat`. Its normal and forwarded-message paths use the shared `apiService.messages.sendMessage` service; the offline retry dispatcher also calls that service. The service is a shared persistence boundary, not a processing boundary: it inserts directly into Supabase `messages` and does not call an Agent_WorkFlow route, classifier, or `AgentServicePipeline`. The separate FastAPI message route is insert-only and is not the path used by the frontend chat screen.

The Agent_WorkFlow pipeline is internally connected: `AgentServicePipeline.process_turn` calls the policy engine, routes to existing specialist agents, invokes the LLM adapter, and returns decisions/replies/silence. It is reachable from its CLI/scenario runner and the explicit, fixture-only `worker.py`; those entrypoints are separate from normal chat. The `SupabaseListener` can poll messages, but the inspected application entrypoints do not start it as a consumer.

The ONNX path is not merely model-file presence: the existing local ONNX test passed, loading `OnnxEmbedder` and running intent/domain inference against the model. That only verifies the standalone Agent_WorkFlow path; normal chat does not reach it. The test asserts warm p50 below 50 ms, but does not print an exact p50, so the prior 6–9 ms figure is not re-verified here.

Group configuration is already represented by `squads.permanent_agent_ids` and a `squad_agent_settings` UI/API surface. However, the current chat-processing listener does not resolve those values, and the standalone pipeline expects a message payload with an explicit `agents` list and settings. Existing group defaults also differ between the frontend and backend, and at least one configured ID (`backend-eng`) is not one of the three Agent_WorkFlow agent IDs.

**Overall status: PARTIALLY OPERATIONAL.** There is one shared frontend message-persistence service and an isolated agent pipeline, but no universal processing boundary joining them. A backend message endpoint/service and configuration resolver should be the single processing path for current and future chat screens; the frontend should call it through the shared message service, not implement orchestration per screen. Supabase service connectivity and deployed schema state remain unverified.

## Component status

| Stage | Status | Finding |
|---|---|---|
| Chat UI → router | **NOT CONNECTED** | The normal Send handler only updates local chat state and calls the frontend message insert. |
| Router → agent selection | **CONNECTED in Agent_WorkFlow** | `PolicyEngine.decide` evaluates deterministic rules and then embedding-based intent/domain matches; it can return a silent decision. |
| Agent selection → `AgentServicePipeline` | **CONNECTED only within the standalone pipeline; NOT CONNECTED from normal chat** | `process_turn` consumes the policy decisions. No normal-chat API call invokes it. |
| Pipeline → response | **PARTIALLY OPERATIONAL** | Selected `BaseAgent` instances call `LLMClient`; the pipeline returns structured decisions and replies to its caller. Normal chat does not call this path. |
| Response → UI | **NOT CONNECTED** | Pipeline results are not returned to the frontend. The normal chat send handler uses the Supabase insert error, not a pipeline result. |
| Chat → Supabase persistence | **CONNECTED IN CODE; LIVE STATE UNVERIFIED** | The frontend client inserts, fetches, and subscribes to `public.messages`. No live service was queried. |
| Supabase/event → worker/pipeline | **NOT CONNECTED as an application runtime** | A polling listener exists, but no inspected app entrypoint starts it. The committed worker reads local fixtures and is opt-in. |

## End-to-end flow

```mermaid
flowchart LR
  subgraph NormalChat["Normal chat runtime"]
    Send["Send button"] --> Handler["AccidentDetectionChat.handleSendMessage"]
    Handler --> Optimistic["chatStore.addMessage (optimistic)"]
    Handler --> Insert["apiService.messages.sendMessage"]
    Insert --> DB["Supabase public.messages"]
    DB --> Realtime["subscribeToSquadMessages"]
    Realtime --> Store["chatStore.addMessage"]
    Store --> UI["Message bubble rendered"]
    Handler -. "no call" .-> Router["AgentServicePipeline / router"]
  end

  subgraph Standalone["Separate Agent_WorkFlow runtime"]
    Source["CLI scenario input or opt-in local fixture worker"] --> Pipeline["AgentServicePipeline.process_turn"]
    Pipeline --> Policy["PolicyEngine: rules, then embedding matches"]
    Policy --> Decision["Agent selection or silent/pass decision"]
    Decision --> Agent["BaseAgent.respond"]
    Agent --> LLM["LLMClient.generate"]
    LLM --> Result["Structured pipeline result to caller"]
    Pipeline -. "only when enabled and configured" .-> Writer["SupabaseWriter"]
    Listener["SupabaseListener.poll_once"] -. "no application loop found" .-> Pipeline
  end
```

## Evidence table

| Component | Actual file/function | Evidence | Status | Impact |
|---|---|---|---|---|
| Send handler | `src/components/AccidentDetectionChat.jsx` — `handleSendMessage` (448–512) | Builds a message payload, adds it optimistically, then calls `apiService.messages.sendMessage`. Offline/failure paths queue `SEND_MESSAGE`; no router/API request follows. | Implemented; bypasses router | The normal message does not produce a routing decision. |
| Frontend message persistence | `src/data/apiService.js` — `messages.sendMessage` (867–918) | Inserts a row into `messages`, maps the inserted row, and returns `{data,error}`. The Send handler checks `error` and does not consume any classification result. | Connected in source; runtime unverified | Persists chat text directly, independently of the agent pipeline. |
| Message loading and realtime | `src/components/AccidentDetectionChat.jsx` (198–259); `src/data/apiService.js` — `getMessages` (819+) and `subscribeToSquadMessages` (1069+) | Loads rows by squad and subscribes to `public.messages` changes filtered by `squad_id`; inserts are mapped into the store. | Connected in source; runtime unverified | Supports message display, not agent processing. |
| Router and classification | `Squad-Backend/Agent_WorkFlow/orchestrator/policy.py` — `PolicyEngine.decide` (170–255) | Checks dedupe/depth and deterministic rules; when not silenced, computes a shared embedding vector and matches intent and agent domains. Uncertain/low-confidence cases can return silent output. | Connected inside Agent_WorkFlow | Classification exists but is not executed by the normal Send path. |
| ONNX embedder | `Squad-Backend/Agent_WorkFlow/orchestrator/embeddings.py` — `OnnxEmbedder` (74–154), `get_embedder` (232–260) | `OnnxEmbedder` loads tokenizer and `onnxruntime.InferenceSession` with `CPUExecutionProvider`; `auto` selects it when a local `.onnx` file exists, otherwise it selects `FakeEmbedder`. The local real-inference test passed (see tests). | Implemented and locally exercised; not reached from normal chat | Confirms current local ONNX inference works, not that normal chat uses it. |
| Agent choice and execution | `Squad-Backend/Agent_WorkFlow/main.py` — `AgentServicePipeline` (53), `process_turn` (90) | Calls `self.policy.decide`, resolves the selected existing agent, calls `runner.respond`, collects replies, and returns decisions/replies/silenced/latency. | Connected within standalone pipeline | Provides the required downstream path once explicitly invoked. |
| LLM response | `Squad-Backend/Agent_WorkFlow/agents/base.py` — `BaseAgent.respond`; `llm/client.py` — `LLMClient.generate` | `respond` builds system/messages and calls `generate`; the adapter dispatches fake, Ollama, or OpenAI-compatible providers according to its configured fallback order. The local worker pins the fake provider. | Implemented; provider depends on entrypoint configuration | No LLM call happens for normal chat because no pipeline is called. |
| Pipeline entrypoints | `Squad-Backend/Agent_WorkFlow/main.py` — `evaluate_turn`/`main`; `worker.py` — `AgentServiceWorker.run_once`, `build_local_worker`, `main` | CLI replay/evaluation and the `--run-local` fixture worker invoke `process_turn`. `worker.py` uses `LocalScenarioSource`, `FakeEmbedder`, fake-only LLM fallback, and `SupabaseWriter(dry_run=True, allow_write=False)`. | Connected for CLI/local dry-run only | This is not a production or normal-chat worker. |
| Supabase listener | `Squad-Backend/Agent_WorkFlow/io/supabase_listener.py` — `SupabaseListener.poll_once`/`fetch_turns` (67–165) | Implements one-shot REST polling and normalizes rows into pipeline turn payloads; the repository search found no application entrypoint instantiating or continuously running it. | Implemented, not connected to app runtime | No evidence that newly inserted chat messages are consumed by the pipeline. |
| Pipeline writer | `Squad-Backend/Agent_WorkFlow/io/supabase_writer.py` — `SupabaseWriter.write_reply` (115+) | Dry-run returns `written=False`; live HTTP writes require dry-run off, explicit allow-write, and non-placeholder settings. The local worker hard-codes dry-run and disallows writes. | Implemented; local path safely disabled | The pipeline can persist only when a caller enables the writer and write path; normal chat does not do so. |
| Backend message route | `Squad-Backend/app/api/v1/messages.py` — `send_message` (24–30) | The route writes through `messages_repo.create` and returns the message. It does not invoke `AgentServicePipeline`. The frontend chat path uses its Supabase client directly rather than this route. | Separate persistence route | This route is not an implicit router/worker trigger. |
| Deliberate-agent route | `Squad-Backend/app/api/v1/agents.py` — `deliberate_agents` (12–24); `app/services/agents/runner_service.py` | Calls a configured `MockAgentRunner` or `LangGraphAgentRunner`, depending on `AGENT_ENGINE`; it does not call `AgentServicePipeline`. No call from the normal chat Send handler was found. | Separate feature path | Its existence does not connect normal chat to the audited router. |
| Agent-run feedback | `src/components/AccidentDetectionChat.jsx` (262–305, 2137+); `src/data/apiService.js` — `getActiveRuns`/`subscribeToAgentRuns` (1282–1335) | UI reads `agent_runs` for queued/thinking statuses. The inspected pipeline does not write `agent_runs`; migration `proposed_migrations/015_create_agent_runs.sql` is explicitly proposed, so deployment is unknown. | Read side only / deployment unverified | No run row means no “agent is thinking” indicator. |
| Activity and router label | `src/components/RightContextualPanel.jsx` (505–536); `src/data/agentRegistry.js` (269–276); `src/data/chatStore.js` — `addActivity` (636) | The panel says the orchestration backend is “Not Connected”; `workspace-router` is a read-only display template. The search found `addActivity` defined but no call sites. | UI feedback intentionally absent | The UI has no live classification/activity source to render. |
| Supabase client configuration | `src/data/supabaseClient.js`; `Squad-Backend/app/db/session.py` | Frontend creates a client only when its `VITE_SUPABASE_*` values are set; backend constructs a client from settings. These are source-level initialization paths only. | Configurable; live connectivity unverified | Client construction is not evidence that credentials, network, authorization, tables, or realtime are working. |

## Root causes, ranked

1. **High confidence — normal chat never invokes the router or pipeline.** The Send handler ends at direct `messages` insertion (or offline queueing). It does not call an API route or worker that invokes `process_turn`. This is the primary integration gap.
2. **High confidence — no pipeline result path reaches chat UI.** The pipeline returns decisions/replies to its caller, but the normal chat handler has no such caller/result to render. The UI renders message rows and separately subscribes to agent-run status; it receives no intent, confidence, decision reason, or pipeline status.
3. **High confidence — no normal-runtime event consumer is wired in the inspected source.** `SupabaseListener` exposes polling methods, while the local worker consumes fixtures. No application-started poll loop or message insert trigger to the pipeline was found.
4. **Medium confidence — agent-run feedback is not backed by the inspected pipeline, and schema deployment is unknown.** The UI reads `agent_runs`; the pipeline does not write those rows, and its migration is under `proposed_migrations`. Whether a deployed project has that table cannot be determined statically.
5. **Unverified, not established as the classification root cause — live Supabase/runtime schema state.** The source includes matching message fields across the UI and migrations, but no live connection, migration history, RLS policy, or realtime publication was checked.

## Why classification is not visible in chat

The normal chat submit handler never asks for classification. Its payload contains message identifiers, sender metadata, text, type, and reply metadata; the browser inserts that payload into `messages`. The table schema has message/agent fields but no router-decision or intent field. Separately, `AgentServicePipeline.process_turn` produces `decisions`, `replies`, `silenced`, and `latency_ms`, but its output remains with its CLI/worker caller. The chat component neither receives nor renders those fields.

`workspace-router` is not evidence of a selected runtime router: the registry defines it as a read-only display template for orchestration “once connected.” The Agent_WorkFlow pipeline's actual selectable specialists are distinct agent configurations. The activity panel explicitly presents the backend as not connected. Therefore, the UI can show a successfully persisted human message while showing no classification or agent activity, without a router failure having occurred at all.

## Supabase and schema findings (static only)

- The frontend fetches, inserts, and subscribes to `public.messages` directly through its Supabase client. The normal insert uses `id`, `squad_id`, `sender_id`, `sender_name`, `role_title`, `text`, `type`, `is_agent`, `agent_id`, `tool_used`, `reactions`, and reply/forwarding/read metadata.
- Migration `002_create_messages_table.sql` defines the base message row with text `id` and `squad_id`; migration `009_add_messaging_features_and_rpc_functions.sql` adds the reply/read/delivery and related fields used by the UI. The source definitions are broadly compatible; no confirmed core message-field mismatch was found.
- The backend FastAPI message route is another persistence path, but it does not call the Agent_WorkFlow pipeline. The frontend chat path does not call that route.
- The worker's `SupabaseWriter` writes a reply to `messages` only when `process_turn(..., write_to_io=True)` is used and the writer is enabled. The local worker's writer is explicitly dry-run and cannot make a live write.
- `agent_runs` is read by the UI, but the schema file is proposed only. The deployed schema and realtime publication cannot be verified without a prohibited live check.
- No migration, trigger, edge function, webhook, or continuously running listener connecting the normal message insert to `AgentServicePipeline` was found in the inspected repository. This is a repository-source finding, not a claim about uninspected deployed infrastructure.
- No Supabase operation was performed, so connection status, RLS behavior, table availability, migration application, and Realtime delivery remain unverified.

## Tests executed

| Command | Result |
|---|---|
| From `Squad-Backend/Agent_WorkFlow`: `.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests\test_worker.py tests\test_io.py tests\test_policy.py tests\test_rules.py -q` | **27 passed in 0.98s.** Local/fake-provider and mock-transport tests; no production Supabase or external LLM call. |
| From `Squad-Backend/Agent_WorkFlow`: `.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests\test_embeddings.py::test_real_onnx_embedder_inputs_caching_and_latency -q` | **1 passed in 2.50s.** Loaded the local ONNX model, ran inference and intent/domain matching. The test asserts warm p50 `< 50 ms`; it does not print an exact p50. |
| From repository root: `node --test tests/agentUi.test.js` | **Not passed / incomplete.** Output marked the “Part A” UI test failed after about 7.7 seconds; the process did not exit. |
| From repository root: `node --test --test-timeout=20000 --test-reporter=spec tests/agentUi.test.js` | **Not passed / incomplete.** Output again marked “Part A” failed after about 7.1 seconds; the process remained active beyond 60 seconds and was stopped. No final assertion detail was emitted, so the cause is unresolved. The test uses mocked Supabase as indicated by its test setup. |

## Confirmed versus unverified

**Confirmed from source or local execution**

- Normal chat's Send handler persists directly to Supabase (or queues a retry) and does not invoke the Agent_WorkFlow router or `AgentServicePipeline`.
- The standalone policy/pipeline/agent/LLM path is connected when invoked by its CLI or local fixture worker.
- Local multilingual-e5-small ONNX loading and inference work in the existing targeted test.
- The local worker uses fixture input, fake routing/LLM, and a dry-run writer; the focused worker/policy/IO tests passed.
- The UI reads message rows and agent-run status separately; it does not render pipeline classification output.

**Not verified**

- Any live Supabase connectivity, credentials, authorization, schema/migration state, RLS, triggers, or Realtime behavior.
- Any production or development runtime execution of the normal chat-to-pipeline path; no such link was found in source.
- Exact current ONNX warm p50; only the test's `< 50 ms` assertion was observed.
- The frontend test's detailed failure cause because its runner did not complete.
- Any external backend/edge-function configuration outside this repository.

## Universal chat integration audit — clarified scope

This addendum supersedes the earlier single-normal-chat-path framing. The intended integration must be applied at shared service/backend boundaries, not implemented in `AccidentDetectionChat` alone.

### Current shared architecture and evidence

| Concern | Actual file/function | Current evidence and implication |
|---|---|---|
| Current chat screen(s) | `src/App.jsx` (3, 127); `src/components/AccidentDetectionChat.jsx` (24) | The application mounts `AccidentDetectionChat` as its chat view. Workspace search found no second frontend chat composer. Direct and group conversations are represented in the same store/screen. Future screens must use the shared message service to inherit processing. |
| User send | `src/components/AccidentDetectionChat.jsx` — `handleSendMessage` (448–512) | Optimistically stores the message, then calls `apiService.messages.sendMessage`; offline and error paths enqueue `SEND_MESSAGE`. This handler does not call an orchestrator. |
| Forwarded send | `src/components/AccidentDetectionChat.jsx` (656) | Forwarded messages also call `apiService.messages.sendMessage`. |
| Shared frontend persistence facade | `src/data/apiService.js` — `messages.sendMessage` (867–918) | This is the only frontend message insert found. It directly inserts into Supabase `messages`; it is not currently a backend processing boundary. Other `messages` operations and realtime subscriptions are also centralized in this service. |
| Offline retry | `src/data/syncManager.js` — `executeAction` (362–363) | Replays `SEND_MESSAGE` through `apiService.messages.sendMessage`, so changing the shared service contract can cover online and retry sends without separate screen-specific orchestrators. Processing must be idempotent because retries may repeat a message ID. |
| Separate backend message route | `Squad-Backend/app/api/v1/messages.py` — `send_message` (25–30) | Persists with `messages_repo.create` and returns the row; it does not call `AgentServicePipeline`. The frontend chat path does not use this route. |
| Frontend group creation | `src/components/CreateSquadModal.jsx` — `handleCreate` (11, 73–85); `src/data/chatStore.js` — `createSquad` (731–794) | The modal passes `selectedAgentIds` (initially `[]`) to the shared store. The store creates local group state and asynchronously calls `apiService.squads.createSquad`. |
| Group persistence/configuration | `src/data/apiService.js` — `squads.createSquad` (547–600), `updatePermanentAgents` (749–756); `src/data/chatStore.js` — `updatePermanentPool` (653–660) | Group rows store `permanent_agent_ids`, governance, and related metadata; memberships are stored separately in `squad_members`. A new UI-created group persists an empty agent list when no agents were selected. |
| Backend group creation path | `Squad-Backend/app/api/v1/squads.py` — `create_squad` (30–33); `app/db/repositories/squads_repo.py` — `create` (67–112); `app/schemas/squad.py` — `SquadCreate` (17–19) | This is a separate API path. Its schema/repository default agent IDs to `backend-eng` and `qa-agent`, unlike the frontend path that supplies `[]`. These defaults are not evidence of processing registration. |
| Group hydration | `src/data/chatStore.js` — `loadSquadsFromSupabase` (151–202); `src/data/apiService.js` — `getUserSquads`/`getSquadById` (around 396–520) | Existing groups hydrate `permanent_agent_ids` into the chat object. The group ID and selected IDs are available to a backend resolver, but the normal message submit does not send the full configuration or ask the backend to resolve it. |
| Per-group agent settings | `src/components/ManageAgentPoolModal.jsx` (7–121); `src/data/apiService.js` — `getSquadAgentSettings`/`upsertSquadAgentSettings` (1400–1460) | The UI reads/writes `squad_agent_settings` for `tech-lead`, `qa-agent`, and `product-mgr`, including enabled/chattiness values. Migration `proposed_migrations/014_create_squad_agent_settings.sql` is proposed, not proof of deployed schema. The Agent_WorkFlow listener does not load this table. |
| Agent configuration supplied to pipeline | `Squad-Backend/Agent_WorkFlow/io/local_source.py` — `default_agent_configs`/`default_settings` (30–42); `io/supabase_listener.py` — constructor (67–90) | The listener accepts optional fixed agent/settings values and otherwise uses static defaults. Its polling method reads messages, not each squad's `permanent_agent_ids` or `squad_agent_settings`. |
| Pipeline's agent IDs and contract | `Squad-Backend/Agent_WorkFlow/main.py` — `build_default_agents` (34–50), `_resolve_agent` (71–81), `process_turn` (90+) | The pipeline constructs `tech-lead`, `qa-agent`, and `product-mgr`; `_resolve_agent` requires a matching ID. The frontend registry also includes `backend-eng` and other templates, while the backend squad schema defaults to `backend-eng`. An explicit supported-ID mapping/validation is required; unknown IDs can be skipped by `_resolve_agent`. |
| Existing result/realtime surfaces | `src/data/apiService.js` — `getActiveRuns`/`subscribeToAgentRuns` (1282–1335); `src/components/AccidentDetectionChat.jsx` (262–305, 2137+); `proposed_migrations/015_create_agent_runs.sql` | The UI reads active runs and listens to `agent_runs`; it retains only queued/thinking rows for the thinking indicator. The proposed table correlates `squad_id` and `trigger_message_id` but requires an `agent_id`, so it does not naturally represent a whole-message silent result with no selected agent. The pipeline does not write these rows. |

### Universal target architecture

```mermaid
flowchart LR
  AnyUI["Any current or future chat screen"] --> Gateway["Shared apiService.messages.sendMessage"]
  Gateway --> Endpoint["Backend message-processing endpoint"]
  Endpoint --> Service["Shared ChatProcessingService"]
  Service --> Register["Authorize, validate, persist/register idempotently"]
  Register --> Context["Resolve squad/type, configured agents, settings"]
  Context --> Queue["Durable per-message processing job"]
  Queue --> Pipeline["Existing AgentServicePipeline.process_turn"]
  Pipeline --> Router["Existing rules + embedding router"]
  Router --> Agents["Existing specialist agents + LLM adapter"]
  Agents --> Result["Safe decisions, replies, or silence/pass"]
  Result --> Store["Persist correlated result and agent reply messages"]
  Store --> Realtime["Existing squad-scoped Supabase Realtime"]
  Realtime --> UI["Correct group's chat/activity view"]
  Create["Any group creation path"] --> Config["Persist group config/default policy"]
  Config --> Context
```

The shared orchestration boundary should live in a backend application service (for example, `app/services/chat_processing_service.py`) called by the canonical backend message endpoint. It should adapt validated, authorized group/message data to the existing `AgentServicePipeline` contract. Do not add routing logic to React components, duplicate specialist agents, or create one integration per screen.

The frontend's `apiService.messages.sendMessage` should become the single client gateway to that endpoint; all existing sends and `SyncManager` retries already pass through it. Preserve optimistic display and offline queue behavior, but require durable idempotency keyed by the client message ID plus squad ID so retrying registration cannot invoke the pipeline twice or create duplicate replies.

The backend should resolve the group on each accepted message, validate membership, and load `permanent_agent_ids`, `squad_agent_settings`, governance, and conversation type. It should normalize/validate selected IDs against the existing Agent_WorkFlow registry and pass the resulting `agents` and `settings` to `process_turn`. This per-message resolution makes newly created groups work without per-group worker registration; it also means creation paths must establish a documented default or intentionally produce a visible silent outcome when no agents are selected.

Use the existing pipeline's `decisions`, `replies`, `silenced`, and `latency_ms`. Persist agent reply rows in `messages` so the existing message Realtime channel delivers them. Persist a safe, group/message-correlated execution result for both replies and silence/pass. The proposed `agent_runs` table is a useful starting point, but currently requires an agent ID and does not expose a turn-level result for zero-agent/silent cases; it also is only proposed. Reconcile this contract before deploying schema. The UI should consume only public classification/decision metadata and status codes, never prompts, hidden reasoning, credentials, or raw provider secrets. Realtime handling must retain/display completed and silent outcomes, not only active thinking states.

### Missing pieces and risks for universal integration

1. **No canonical processing boundary:** the frontend service writes directly to Supabase, while the FastAPI message route is also insert-only. Neither invokes the shared pipeline.
2. **No active consumer:** `SupabaseListener` exposes polling but is not started by an application entrypoint and does not resolve group-specific agent/settings data. The local fixture worker is opt-in and not a production worker.
3. **Group defaults disagree:** the UI group-creation path persists `[]` when the user has not selected agents; the separate backend schema defaults to `backend-eng` and `qa-agent`. Establish one documented default/empty-pool behavior.
4. **Agent-ID incompatibility:** the UI and backend squad schema offer/store IDs outside the three Agent_WorkFlow specialist IDs. Add an explicit registry mapping or reject unsupported IDs visibly; do not silently skip them.
5. **Settings migration is proposed:** `squad_agent_settings` is used by the UI but its migration is under `proposed_migrations`. Runtime availability and policy semantics are unverified.
6. **Silent results lack a delivered record:** a no-agent or pass decision may create no reply message. The current active-run UI removes completed statuses, and the proposed `agent_runs` row requires an agent ID. A turn-level result/status contract is needed.
7. **Retry and concurrency risk:** current offline queueing can replay sends. The pipeline's in-memory dedupe is not a durable job claim; a persistent unique key/lease is required before asynchronous universal processing.
8. **Security and information boundary:** the backend must authenticate the sender, authorize squad membership, scope all reads/writes by the correct `squad_id`, and persist only safe decision metadata. Do not trust client-supplied agent config or expose hidden reasoning.
9. **Live schema/connectivity remain unverified:** this audit did not contact Supabase or establish whether proposed migrations, RLS, or Realtime publication are deployed.

### Incremental implementation plan

1. **Define the contract and configuration rules.** Specify the message/event IDs, supported chat types, group membership check, selected-agent ID mapping, default/empty-agent behavior, and public result fields. Decide whether a direct chat is processed or intentionally excluded by policy.
2. **Add one backend orchestration service and route.** Keep persistence and auth at the backend boundary; call the existing pipeline only after validation. Do not create per-screen calls or another router.
3. **Add durable, idempotent registration and a worker.** Persist the incoming message and processing job atomically (or use an equivalent outbox), keyed by squad/message. The worker resolves current group configuration and calls `AgentServicePipeline`; it must report/retry failures without duplicate execution.
4. **Persist results and use scoped Realtime.** Store agent replies as normal correlated `messages`. Add/adjust a turn-level run/result record for classification, decisions, silence/pass, and failure status; publish safe fields through the existing squad-scoped realtime mechanism. Keep raw prompts and hidden reasoning private.
5. **Switch only the shared frontend service.** Route `apiService.messages.sendMessage` and its queued retries to the backend boundary while preserving current optimistic/offline UX. Existing screens then inherit the same processing path; future screens must use this service contract.
6. **Enable development integration only after local tests and explicit approval.** Verify schema/RLS/Realtime against a non-production environment. This audit does not authorize or perform any live Supabase integration.

### Tests required before integration is considered complete

- **Shared gateway coverage:** assert normal group sends, forwarded sends, offline `SEND_MESSAGE` replay, and each current chat view use the shared service and reach the same backend contract. The current workspace has one mounted chat screen; add a service-contract test so future screens cannot create a separate processing path.
- **Group lifecycle coverage:** create a group through `CreateSquadModal`/`chatStore`, verify persisted agent IDs/settings are resolved on its first message without per-group setup, and test both explicit selection and the empty/default case. Cover the separate backend squad-creation route or remove its divergent default.
- **Configuration isolation:** create two groups with different agent pools/settings and prove each message sees only its own context. Test supported aliases and unsupported IDs.
- **Pipeline outcomes:** with fake embedder and fake LLM, prove the existing pipeline receives the correct squad/message/recent/config, returns routed replies for a matching case, and persists/returns silence/pass without an agent reply.
- **Idempotency/recovery:** replay the same message ID and simulate concurrent delivery/worker restart; prove one processing result and no duplicate reply while failed jobs remain observable/retryable.
- **Realtime/UI correlation:** verify reply rows and completed/silent result events are delivered only to the matching squad, and that the UI displays success, failure, and silence without showing hidden reasoning.
- **Safety:** use local fixtures, fake providers, and mocked Supabase transports; assert no provider network request, no live database write in dry-run, no secret in outputs, and no cross-group data access.

No tests for this universal integration were run because this task is audit/planning only and no implementation was made. The earlier local test results above remain evidence for the existing standalone pipeline and ONNX embedder, not for universal chat integration.
