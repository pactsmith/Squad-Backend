# Synapse Agent Layer — Proposed Database Schema (Migrations 012–020)

## ⚠️ Status: PROPOSED ONLY — Not Applied to Any Supabase Project

These migrations have **not been executed** on any database. They are design artefacts for review. Apply only to a dedicated **test** Supabase project following the execution order below.

---

## What This PR Contains

### Migration 012 — `Agent_WorkFlow/proposed_migrations/`
| File | Purpose |
|------|---------|
| `012_create_agent_shadow_logs.sql` | Baseline decision audit log table (`agent_decision_shadow_logs`). Stores SHA-256 text hashes only — no raw message text. |

### Migrations 013–020 — `proposed_migrations/`
| File | Purpose |
|------|---------|
| `013_create_rls_helper_functions.sql` | **Must be applied first.** Creates `is_squad_member()` and `is_squad_admin()` SECURITY DEFINER helpers used by all agent RLS policies. |
| `014_create_squad_agent_settings.sql` | Per-squad, per-agent config: enabled/disabled, chattiness (silent/balanced/proactive), rate-limit overrides. |
| `015_create_agent_runs.sql` | Tracks every agent reply attempt lifecycle (queued → thinking → replied/silenced/failed/cancelled). Frontend subscribes to Realtime status changes to show "agent is thinking." |
| `016_extend_agent_decision_shadow_logs.sql` | Extends 012: adds `run_id` FK, `rule_hit`, `confidence`, `urgency`, `trace_id`, and `expires_at` (90-day retention). |
| `017_create_agent_tool_calls.sql` | Audits agent tool invocations. SQL-enforced: `read_only = true`, destructive verb names blocked by CHECK constraint. |
| `018_create_agent_approvals.sql` | Human-in-the-loop gate for sensitive agent actions. 15-minute expiry; column-scoped UPDATE for squad admins only. |
| `019_create_agent_feedback.sql` | User thumbs-up/down/dismiss on agent messages. UNIQUE(message_id, user_id) enforces one-row-per-user-per-message. |
| `020_enable_realtime_for_agent_tables.sql` | Adds `agent_runs` and `agent_approvals` to `supabase_realtime` publication (REPLICA IDENTITY DEFAULT). |

### Tests — `tests/rls/`
| File | Purpose |
|------|---------|
| `agent_schema_tests.sql` | Unexecuted RLS verification suite. Covers service-role writes, anon deny, cross-squad isolation, feedback ownership, approval gate, and tool-call constraints. Run on a test DB after applying all migrations. |

---

## Execution Order

```
012 → 013 → 014 → 015 → 016 → 017 → 018 → 019 → 020
```

**013 must be first** because all RLS policies on tables 014–020 call `is_squad_member()` or `is_squad_admin()` defined in 013. Apply 012 (shadow log baseline) before 016 (which extends it).

---

## Security Design

| Concern | Measure |
|---------|---------|
| No raw text in DB | Only SHA-256 `text_hash` stored in shadow logs; `args_hash` in tool calls |
| Destructive tools blocked | SQL CHECK regex rejects names matching delete/drop/truncate/update/insert/write/push/merge/rm/exec/kill |
| `read_only` enforced | `agent_tool_calls.read_only` has `CHECK (read_only = true)` |
| RLS on all 6 tables | SELECT scoped to squad members; writes require service_role (or squad admin for approvals/settings) |
| Approval gate | Column-level UPDATE grant prevents tampering with `requested_action`, `expires_at`; RLS enforces non-expired + admin |
| Feedback spoofing blocked | INSERT policy verifies `user_id = auth.uid()` and message is `is_agent = true` in same squad |
| Helper function security | SECURITY DEFINER + `SET search_path = ''` prevents hijacking; EXECUTE revoked from PUBLIC and anon |
| Realtime scoped | Realtime publication respects RLS; clients only receive events for their squads |
| No production refs | No hardcoded project refs, URLs, or credentials anywhere in SQL |

---

## Tables Introduced

| Table | Schema | Realtime | RLS | Service writes | Client reads |
|-------|--------|----------|-----|---------------|--------------|
| `agent_decision_shadow_logs` | public | ❌ | ✅ | ✅ | Squad members |
| `squad_agent_settings` | public | ❌ | ✅ | ✅ | Squad members; admins write |
| `agent_runs` | public | ✅ (020) | ✅ | ✅ | Squad members |
| `agent_tool_calls` | public | ❌ | ✅ | ✅ | Squad members |
| `agent_approvals` | public | ✅ (020) | ✅ | ✅ | Members read; admins decide |
| `agent_feedback` | public | ❌ | ✅ | ✅ | Squad members |

---

## Remaining Concerns / Open Items

1. **Migration 012 lives in `Agent_WorkFlow/proposed_migrations/`** (alongside the Python worker) rather than the top-level `proposed_migrations/`. This PR consolidates both locations but the final apply strategy should decide canonical location.
2. **`agent_id` CHECK constraint** in 014–019 is hardcoded to `('tech-lead', 'qa-agent', 'product-mgr')`. Adding agents later requires an ALTER TABLE or introducing an `agents` catalog table (design note in DESIGN.md suggests holding off until roster exceeds 5).
3. **90-day retention purge** for `agent_decision_shadow_logs` requires a backend worker or pg_cron job — not included in these migrations.
4. **15-minute approval expiry sweep** (pending → expired) requires a background job or pg_cron — not included.
5. **RLS test suite** (`tests/rls/agent_schema_tests.sql`) is unexecuted. Run it on a test database after applying all migrations to verify isolation.
6. **`agent_feedback` read privacy**: Squad members can currently read all feedback in their squad including peers' `reason` text. If individual reasons should be private, change SELECT policy to `user_id = auth.uid() OR is_squad_admin(squad_id)`.

---

## Do Not Merge Until

- [ ] Migrations applied and tested on a dedicated Supabase **test** project
- [ ] RLS test suite (`tests/rls/agent_schema_tests.sql`) executed and all assertions pass
- [ ] Python worker (`feat/live-mode`) confirmed compatible with these table names and columns
- [ ] Frontend (`feat/agent-ui`) confirmed compatible with `agent_runs`, `squad_agent_settings`, `agent_feedback` schemas
