-- ============================================================================
-- Proposed Migration 020: Enable Realtime for Agent Runs & Approvals
-- STATUS: PROPOSED ONLY — DO NOT AUTO-EXECUTE AGAINST LIVE SUPABASE.
--
-- Purpose:
--   Adds ONLY public.agent_runs and public.agent_approvals to the
--   supabase_realtime publication with REPLICA IDENTITY DEFAULT:
--     - agent_runs: drives live "agent is thinking" UI indicator.
--     - agent_approvals: drives live human-in-the-loop approval prompts.
--   Leaves squad_agent_settings, agent_decision_shadow_logs, agent_tool_calls,
--   and agent_feedback unpublished (audit/analytics/low-frequency tables).
--
-- Dependencies:
--   - public.agent_runs (015), public.agent_approvals (018)
--
-- Risks:
--   - Realtime respects RLS SELECT policies; clients only receive events for
--     squads where is_squad_member(squad_id) is true.
--   - REPLICA IDENTITY DEFAULT sends PK on DELETE and full new row on
--     INSERT/UPDATE, avoiding WAL/payload bloat of REPLICA IDENTITY FULL.
--
-- Rollback SQL:
--   BEGIN;
--   ALTER PUBLICATION supabase_realtime DROP TABLE IF EXISTS public.agent_runs;
--   ALTER PUBLICATION supabase_realtime DROP TABLE IF EXISTS public.agent_approvals;
--   COMMIT;
-- ============================================================================

BEGIN;

ALTER TABLE public.agent_runs REPLICA IDENTITY DEFAULT;
ALTER TABLE public.agent_approvals REPLICA IDENTITY DEFAULT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_publication_tables
        WHERE pubname = 'supabase_realtime'
          AND schemaname = 'public'
          AND tablename = 'agent_runs'
    ) THEN
        ALTER PUBLICATION supabase_realtime ADD TABLE public.agent_runs;
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_publication_tables
        WHERE pubname = 'supabase_realtime'
          AND schemaname = 'public'
          AND tablename = 'agent_approvals'
    ) THEN
        ALTER PUBLICATION supabase_realtime ADD TABLE public.agent_approvals;
    END IF;
END $$;

COMMIT;
