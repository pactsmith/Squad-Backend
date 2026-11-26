-- ============================================================================
-- Proposed Migration 017: Agent Tool Calls Table (Read-Only Enforced)
-- STATUS: PROPOSED ONLY — DO NOT AUTO-EXECUTE AGAINST LIVE SUPABASE.
--
-- Purpose:
--   Audits every read-only tool invocation made during an agent_run. Stores
--   args_hash (no raw arguments or message text) and a bounded result_summary.
--   Enforces read_only = true and blocks destructive verb tool names in SQL.
--
-- Dependencies:
--   - public.squads (001), public.is_squad_member (013), public.agent_runs (015)
--
-- Risks:
--   - Composite FK (run_id, squad_id) -> agent_runs(id, squad_id) prevents
--     cross-squad mismatch but requires service_role writer to pass matching
--     squad_id.
--
-- Rollback SQL:
--   BEGIN;
--   DROP TABLE IF EXISTS public.agent_tool_calls;
--   COMMIT;
-- ============================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS public.agent_tool_calls (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id UUID NOT NULL REFERENCES public.agent_runs(id) ON DELETE CASCADE,
    squad_id TEXT NOT NULL REFERENCES public.squads(id) ON DELETE CASCADE,
    tool_name TEXT NOT NULL CHECK (
        char_length(trim(tool_name)) > 0
        AND tool_name !~* '(^|_)(delete|drop|truncate|update|insert|write|push|merge|force|rm|exec|kill)(_|$)'
    ),
    read_only BOOLEAN NOT NULL DEFAULT true CHECK (read_only = true),
    args_hash TEXT NOT NULL CHECK (char_length(trim(args_hash)) > 0),
    result_summary TEXT CHECK (result_summary IS NULL OR char_length(result_summary) <= 1000),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'success', 'failed', 'blocked')),
    duration_ms DOUBLE PRECISION CHECK (duration_ms IS NULL OR duration_ms >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now()),
    CONSTRAINT fk_agent_tool_calls_run_squad
        FOREIGN KEY (run_id, squad_id) REFERENCES public.agent_runs(id, squad_id) ON DELETE CASCADE
);

-- Foreign key & query filter indexes
CREATE INDEX IF NOT EXISTS idx_agent_tool_calls_run_id
    ON public.agent_tool_calls (run_id);

CREATE INDEX IF NOT EXISTS idx_agent_tool_calls_squad_created
    ON public.agent_tool_calls (squad_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_agent_tool_calls_status
    ON public.agent_tool_calls (status);

-- Least-privilege grants (service_role writes; clients read only)
REVOKE ALL ON public.agent_tool_calls FROM PUBLIC, anon;
GRANT SELECT ON public.agent_tool_calls TO authenticated;
GRANT ALL ON public.agent_tool_calls TO service_role;

-- Row Level Security
ALTER TABLE public.agent_tool_calls ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Squad members can read agent tool calls" ON public.agent_tool_calls;
CREATE POLICY "Squad members can read agent tool calls"
    ON public.agent_tool_calls
    FOR SELECT
    TO authenticated
    USING ((select public.is_squad_member(squad_id)));

COMMIT;
