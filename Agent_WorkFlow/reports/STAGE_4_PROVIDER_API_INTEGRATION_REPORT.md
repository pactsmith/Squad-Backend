# Stage 4: Provider API Integration Report (OpenRouter, Gemini, DeepSeek)

**Status:** **COMPLETE (Mocked Local Verification Only — No Real Provider Calls)**

---

## 1. Stage 3 / 3.1 Evidence Gate Decision

**`PASS` (with Stage 3.1 implemented and isolated PostgreSQL 16 validated; migration `021` unapplied on live Supabase)**

- **Message schema & Realtime compatibility:** Verified `public.messages` (`002` + `009`) matches `MessagesRepository`, `apiService.js`, `chatStore.js`, and `AgentMessageBubble.jsx`, with deterministic reply IDs (`agent-{agent_id}-{trigger_id}`) and ID-based UI deduplication.
- **Concurrent duplicate requests & fencing:** Verified via Stage 3.1 `021_add_message_processing_state.sql` against a disposable PostgreSQL 16.15 cluster (`claim_message_workflow`, `renew_message_workflow_lease`, `persist_agent_reply_fenced`, `finish_message_workflow`): in-flight duplicates return HTTP `202` (`processing_status: "processing"`), expired claims cannot renew/persist/finalize, and concurrent `FOR UPDATE` vs reclaim races are serialized cleanly.
- **Workflow failure & retry behavior:** Transient failures are retryable up to 5 attempts using the same stable `id`; configuration and permanent errors are non-retryable.
- **Frontend test stability:** `npm test` (`storageCleanup.test.js`, `securityAndRealtime.test.js`, `agentUi.test.js`) passed `6/6` in `42.4s` (exit code `0`, natural exit).

---

## 2. Existing Provider Abstraction Discovered

- `Agent_WorkFlow/llm/client.py` (`LLMClient`, `LLMCallMeta`, `LLMError`, `ProviderConfigError`) already served as the single provider adapter called by `BaseAgent.respond` (`Agent_WorkFlow/agents/base.py`) inside `AgentServicePipeline.process_turn` (`Agent_WorkFlow/main.py`).
- Previously supported: `"fake"` (default), `"ollama"`, and generic `"openai_compat"`.

---

## 3. Provider Adapters Implemented

Extended `Agent_WorkFlow/llm/client.py` (`LLMClient`) without introducing a second abstraction or changing `AgentServicePipeline` / `BaseAgent` interfaces:

1. **OpenRouter (`"openrouter"`):** Uses `_call_openai_style("openrouter", ...)` against `OPENROUTER_BASE_URL` (default `https://openrouter.ai/api/v1`) `/chat/completions` with `Authorization: Bearer <OPENROUTER_API_KEY>`, supporting both streaming SSE and non-streaming JSON.
2. **DeepSeek (`"deepseek"`):** Uses `_call_openai_style("deepseek", ...)` against `DEEPSEEK_BASE_URL` (default `https://api.deepseek.com/v1`) `/chat/completions` with `Authorization: Bearer <DEEPSEEK_API_KEY>`, supporting both streaming SSE and non-streaming JSON.
3. **Google Gemini (`"gemini"`):** Uses `_call_gemini(...)` against `GEMINI_BASE_URL` (default `https://generativelanguage.googleapis.com/v1beta`) `/models/{model}:generateContent` and `:streamGenerateContent?alt=sse`, sending `GEMINI_API_KEY` strictly via the `x-goog-api-key` header (never in the URL) and converting `system_instruction` + `contents` (`user` / `model` roles).

---

## 4. Environment Variables & Model Configuration

- **Provider selection:** `LLM_PROVIDER` (default `"fake"`), `LLM_FALLBACK_ORDER` (explicitly configured; default `""` for remote providers, never falling back from `"fake"`), `LLM_TIMEOUT_SEC` (default `15.0`), `LLM_MAX_RETRIES` (default `0`, bounded `0..3`).
- **OpenRouter:** `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`, optional `OPENROUTER_BASE_URL`.
- **Google Gemini:** `GEMINI_API_KEY`, `GEMINI_MODEL`, optional `GEMINI_BASE_URL`.
- **DeepSeek:** `DEEPSEEK_API_KEY`, `DEEPSEEK_MODEL`, optional `DEEPSEEK_BASE_URL`.
- **Existing:** `OLLAMA_MODEL`, `OLLAMA_BASE_URL`, `OPENAI_COMPAT_API_KEY`, `OPENAI_COMPAT_MODEL`, `OPENAI_COMPAT_BASE_URL`.

---

## 5. Error Classification, Fallback & Timeout Behavior

- Added typed `LLMError` subclasses: `ProviderConfigError`, `ProviderAuthError` (`401`/`403`), `ProviderRateLimitError` (`429`), `ProviderTimeoutError` (`httpx.TimeoutException`), and `ProviderResponseError` (malformed JSON, empty/missing candidates/choices, other HTTP errors).
- Transient errors (`ProviderTimeoutError`, `ProviderRateLimitError`, HTTP `5xx`) retry up to `max_retries` (bounded `0..3`). `ProviderConfigError`, `ProviderAuthError`, and malformed JSON `ProviderResponseError` do not retry and fall back only if `fallback_order` explicitly includes another provider.
- Prompts, chat history, and API keys are never logged or embedded in exception messages.

---

## 6. Fake-Provider Safety Verification

- Default `LLMClient()` remains `provider="fake", fallback_order=("fake",)`.
- `LLMClient(provider="fake", fallback_order=["openrouter", "gemini"])` forces `fallback_order == ("fake",)` so fake-provider failures never trigger remote providers.
- `Agent_WorkFlow/worker.py` (`build_local_worker`) and `app/services/chat_processing_service.py` (`build_default_chat_processing_service`) remain pinned to `LLMClient(provider="fake", fallback_order=("fake",))`.

---

## 7. Exact Test Commands, Counts & Exit Codes

1. `Agent_WorkFlow\.venv\Scripts\python.exe -m pytest Agent_WorkFlow/tests/test_llm_client.py`
   - **10 passed** in `0.38s` (exit code `0`).
2. `Agent_WorkFlow\.venv\Scripts\python.exe -m pytest tests/test_agent_configuration_contract.py tests/test_chat_processing_service.py Agent_WorkFlow/tests/test_worker.py`
   - **52 passed** in `0.77s` (exit code `0`).
3. `Squad-Backend\.venv\Scripts\python.exe -m unittest -v tests/test_universal_chat_router.py tests/test_stage3_evidence_review.py`
   - **10 passed** in `0.510s` (exit code `0`).
4. `git -C D:\SquadChat diff --check` & `git -C D:\SquadChat\Squad-Backend diff --check`
   - **exit code `0`**.
5. **Frontend tests:** Not re-run in Stage 4 because no frontend files were modified in Stage 4 (`npm test` passed `6/6` in Stage 3.1).

---

## 8. Exact Files Changed in Stage 4

- `Squad-Backend/Agent_WorkFlow/llm/client.py` — Added `openrouter`, `deepseek`, and `gemini` adapters, typed error classes, bounded transient retries, and strict `fake`-provider isolation.
- `Squad-Backend/Agent_WorkFlow/tests/test_llm_client.py` — Added mocked tests for OpenRouter, DeepSeek, Gemini, auth/429/timeout/malformed-response errors, fallback, secret redaction, and `AgentServicePipeline` integration.
- `Squad-Backend/Agent_WorkFlow/reports/STAGE_4_PROVIDER_API_INTEGRATION_REPORT.md` — This report.

---

## 9. Remaining Limitations & Migration Proposals

- All Stage 4 provider tests used `httpx.MockTransport`; live OpenRouter, Gemini, and DeepSeek API compatibility is **not** verified until owner-approved live smoke testing.
- `proposed_migrations/021_add_message_processing_state.sql` and `014`–`020` remain unapplied on live Supabase.
- `tests/test_auth_membership.py` remains unrun as a standalone pytest suite due to the Python 3.12/3.14 venv split.

---

## 10. Git Branch, HEAD & Safety Confirmations

| Repository | Branch | HEAD Before | HEAD After |
|---|---|---|---|
| Outer `D:\SquadChat` | `feat/agent-ui` | `9af3df9f0afc1a23c3e01d2aa105dfa12dc40e4e` | `9af3df9f0afc1a23c3e01d2aa105dfa12dc40e4e` |
| Nested `D:\SquadChat\Squad-Backend` | `feat/agent-schema-pr` | `42bf216361c1ded525c548508ce6de805e48f201` | `42bf216361c1ded525c548508ce6de805e48f201` |

- **Unstaged and uncommitted:** Confirmed; no `git add`, `git commit`, `git push`, or destructive Git command was executed.
- **No live provider calls or Supabase writes:** Confirmed; all provider tests used `httpx.MockTransport` and fake/local fixtures.
