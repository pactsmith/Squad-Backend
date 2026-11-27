# Stage 1: Authentication and Squad Membership Boundary

## 1. Executive result

Implemented a local, injectable authentication and squad-membership authorization boundary. Supabase Auth verifies the bearer access token, and the resulting user UUID is used for an exact squad-membership lookup. The boundary is not connected to a route or to `ChatProcessingService`; normal chat behavior is unchanged.

## 2. Files changed

- `app/security/__init__.py` — establishes the security package.
- `app/security/auth.py` — typed principal, Supabase Auth token verifier, stable authentication errors, and FastAPI principal dependency.
- `app/security/squad_access.py` — injectable membership authorizer, typed authorized-squad context, and FastAPI authorization dependency.
- `app/db/repositories/squads_repo.py` — adds a membership lookup filtered by both `squad_id` and `user_id`.
- `tests/test_auth_membership.py` — local fake-based tests for token verification behavior, identity isolation, membership authorization, safe errors, and repository query scope.
- `Agent_WorkFlow/reports/STAGE_1_AUTH_MEMBERSHIP_IMPLEMENTATION_REPORT.md` — this report.

No route, message POST handler, frontend code, migration, processing service, agent pipeline, or worker was changed.

## 3. Authentication method and trust assumptions

`SupabaseAuthTokenVerifier.verify` in `app/security/auth.py` delegates verification to the configured Supabase Auth client’s `get_user(access_token)` method. The method passes the bearer token explicitly and derives the principal UUID from the returned Auth user ID. No local JWT decoding, signing secret, or JWKS configuration was found, so signature, expiry, issuer, and audience acceptance are delegated to the configured Supabase Auth service. The verifier rejects Auth service token errors and rejects missing or non-UUID user IDs.

`get_access_token_verifier` obtains the existing `supabase_client.auth` object. `app/config.py` and `app/db/session.py` show that the underlying client can use the configured service-role key as its project API key. That key is transport configuration only: it is not used as the user identity. The tested verifier passes the caller's bearer token to `get_user` and returns only the user ID from that response.

Trust assumptions and deployment requirements:

- The configured Supabase project/Auth service must be the intended issuer and must enforce its token-signature, expiry, issuer, and audience rules.
- The project configuration and secrets were not inspected from a live deployment.
- The first actual use of the verifier will make an Auth request to the configured Supabase project; no such request was made in this task.

## 4. Authenticated principal contract

`AuthenticatedPrincipal` is an immutable object containing only `user_id: UUID`. `get_authenticated_principal` reads `Authorization: Bearer <access-token>` and delegates to the injected `AccessTokenVerifier`. Neither request-body sender IDs nor client role/membership claims are inputs to this dependency. Invalid or absent credentials fail closed.

## 5. Squad membership authorization contract

`SquadMembershipAuthorizer.authorize` in `app/security/squad_access.py` takes an `AuthenticatedPrincipal` and requested squad ID. It queries `SquadMembershipRepository.get_membership` using both the requested squad ID and `str(principal.user_id)`, then checks that the returned row matches both values and contains a supported stored role (`owner`, `admin`, or `member`). Only that trusted row's role is copied to `AuthorizedSquadContext`.

`SquadsRepository.get_membership` in `app/db/repositories/squads_repo.py` implements the scoped lookup against `squad_members`. A missing membership is denied; malformed or mismatched repository data fails closed. Missing squads and non-members receive the same safe 404 response.

The existing database client may use service-role credentials and can bypass RLS. This implementation does not claim that a successful service-role query proves RLS enforcement; authorization comes from the explicit membership lookup constrained by the verified principal's UUID.

## 6. Public error behavior

| Condition | HTTP status | Stable code |
|---|---:|---|
| Missing bearer credential | 401 | `authentication_required` |
| Malformed bearer header | 401 | `invalid_authorization_header` |
| Invalid, expired, malformed, or unusable token identity | 401 | `invalid_access_token` |
| Auth verification unavailable | 503 | `authentication_service_unavailable` |
| Squad missing or membership absent | 404 | `squad_access_denied` |
| Membership lookup/data cannot be trusted | 503 | `squad_authorization_unavailable` |

Public responses and logs do not include bearer tokens, JWT contents, secret values, or raw provider/repository exception text. Failure logs include only the exception type (and the requested squad ID for membership lookup failures).

## 7. Test coverage and results

All tests use local fakes; no live Auth, Supabase database, or LLM service was contacted.

- New authentication and membership tests: **23 passed**.
- Existing processing-boundary tests: **23 passed**.
- Existing local worker safety tests: **4 passed**.
- `git diff --check`: passed.

Exact successful commands:

```powershell
# Auth and membership tests; the backend environment lacks pytest, so the existing
# pytest installation is appended without installing packages.
Set-Location 'D:\SquadChat\Squad-Backend'
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD='1'
.\.venv\Scripts\python.exe -c "import sys; sys.path.append(r'C:\Users\LapX\AppData\Local\Programs\Python\Python312\Lib\site-packages'); sys.path.append(r'D:\SquadChat\Squad-Backend\Agent_WorkFlow\.venv\Lib\site-packages'); import pytest; raise SystemExit(pytest.main([r'tests\test_auth_membership.py']))"

# Existing processing-boundary tests, using the Agent_WorkFlow Python 3.12
# environment plus the backend dependency path.
Set-Location 'D:\SquadChat\Squad-Backend'
.\Agent_WorkFlow\.venv\Scripts\python.exe -c "import sys; sys.path.append(r'D:\SquadChat\Squad-Backend\.venv\Lib\site-packages'); import pytest; raise SystemExit(pytest.main([r'tests\test_chat_processing_service.py']))"

# Existing local worker safety tests.
Set-Location 'D:\SquadChat\Squad-Backend'
.\Agent_WorkFlow\.venv\Scripts\python.exe -m pytest Agent_WorkFlow\tests\test_worker.py
```

The first direct attempt to run pytest from `Squad-Backend\.venv` could not start because that environment does not contain pytest. No package was installed; the successful runs above reused existing local Python environments and their installed pytest.

An initial mixed-interpreter test attempt also failed during collection because native dependencies from the Python 3.12 worker environment were loaded into Python 3.14. The successful commands above keep each suite on a compatible interpreter; no checks remain skipped or inconclusive.

## 8. Security limitations and deployment requirements

- The new dependencies are not attached to any route. Existing routes, including message routes, remain unchanged and do not gain authentication from this stage.
- Runtime token verification depends on network access to the configured Supabase Auth service and its project configuration; that integration was not deployment-tested.
- Membership lookup uses the existing backend database client. The service-role key, if configured, is privileged; verify database access policy and deployment configuration separately. This code does not establish or claim RLS enforcement.
- No governance/permission checks beyond membership and the stored role's validity are implemented.
- No production token, project configuration, live database row, migration, or RLS policy was verified.

## 9. Required before a message endpoint uses this boundary

1. Add a future route that depends on `get_authenticated_principal` and `get_authorized_squad_context`; do not accept caller identity or role as trusted request data.
2. Derive and validate squad configuration, conversation context, and reply references server-side.
3. Decide and enforce any role/governance requirements beyond membership.
4. Verify the deployed Supabase Auth project settings and the backend database/RLS access model.
5. Add route-level tests proving dependency wiring and ensure endpoint errors remain safe.

No message endpoint or processing integration was added here.

## 10. Repository state and preservation

No files were staged, committed, pushed, reset, cleaned, checked out, or amended.

### Before Stage 1 edits

| Repository | Branch / HEAD | Existing status |
|---|---|---|
| Outer `D:\SquadChat` | `feat/agent-ui` / `0deb05fa989d1fb507ca845f8a1f8e0f4955d0a2` | Modified: `package.json`, `package-lock.json`; untracked: `Squad-Backend/`, `tests/agentUi.test.js`, `tests/scratch_test.js`; nothing staged. |
| Nested `D:\SquadChat\Squad-Backend` | `feat/agent-schema-pr` / `42bf216361c1ded525c548508ce6de805e48f201` | Untracked pre-existing: `app/schemas/chat_processing.py`, `app/services/chat_processing_service.py`, `tests/test_chat_processing_service.py`, `Agent_WorkFlow/reports/`; no tracked modifications or staged files. |

### After Stage 1 edits

| Repository | Branch / HEAD | Final status |
|---|---|---|
| Outer `D:\SquadChat` | `feat/agent-ui` / `0deb05fa989d1fb507ca845f8a1f8e0f4955d0a2` | Unchanged: modified `package.json`, `package-lock.json`; untracked `Squad-Backend/`, `tests/agentUi.test.js`, `tests/scratch_test.js`; nothing staged. |
| Nested `D:\SquadChat\Squad-Backend` | `feat/agent-schema-pr` / `42bf216361c1ded525c548508ce6de805e48f201` | Modified: `app/db/repositories/squads_repo.py`; untracked: pre-existing processing files and reports, plus `app/security/` and `tests/test_auth_membership.py`; nothing staged. |

The worker fake-only/dry-run fix, prior audit/review reports, processing-boundary files, outer package changes, and frontend tests remain present and unmodified by this Stage 1 work. No frontend, endpoint, migration, live Supabase data, or provider integration was performed.
