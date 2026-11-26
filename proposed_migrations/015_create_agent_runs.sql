-- ============================================================================
-- Proposed Migration 015: Agent Runs Execution Table
-- STATUS: PROPOSED ONLY — DO NOT AUTO-EXECUTE AGAINST LIVE SUPABASE.
--
-- Purpose:
--   Tracks one row per Synapse agent reply attempt (status lifecycle: queued ->
--   thinking -> replied | silenced | failed | cancelled), latency, LLM provider,
--   token counts, and reply message link. Frontend subscribes to status changes
--   via Realtime to show "agent is thinking".
--
-- Dependencies:
--   - public.squads (001), public.messages (002), public.is_squad_member (013)
--
-- Risks:
--   - High write volume on busy squads; indexes cover squad timeline and active
--     status filtering without full-table scans.
--   - Contains no raw message text (references message IDs only).
--
-- Rollback SQL:
--   BEGIN;
--   DROP TABLE IF EXISTS public.agent_runs;
--   COMMIT;
-- ============================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS public.agent_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    squad_id TEXT NOT NULL REFERENCES public.squads(id) ON DELETE CASCADE,
    trigger_message_id TEXT NOT NULL REFERENCES public.messages(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL CHECK (agent_id IN ('tech-lead', 'qa-agent', 'product-mgr')),
    mode TEXT NOT NULL CHECK (mode IN ('none', 'react', 'suggest', 'reply', 'interrupt')),
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'thinking', 'replied', 'silenced', 'failed', 'cancelled')),
    reason_code TEXT,
    latency_ms DOUBLE PRECISION CHECK (latency_ms IS NULL OR latency_ms >= 0),
    error_code TEXT,
    llm_provider TEXT
        CHECK (llm_provider IS NULL OR llm_provider IN ('fake', 'ollama', 'openai_compat', 'none')),
    prompt_tokens INTEGER CHECK (prompt_tokens IS NULL OR prompt_tokens >= 0),
    completion_tokens INTEGER CHECK (completion_tokens IS NULL OR completion_tokens >= 0),
    total_tokens INTEGER CHECK (total_tokens IS NULL OR total_tokens >= 0),
    reply_message_id TEXT REFERENCES public.messages(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now()),
    finished_at TIMESTAMPTZ CHECK (finished_at IS NULL OR finished_at >= created_at),
    CONSTRAINT uq_agent_runs_id_squad UNIQUE (id, squad_id)
);

-- Foreign key & query filter indexes
CREATE INDEX IF NOT EXISTS idx_agent_runs_squad_created
    ON public.agent_runs (squad_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_agent_runs_squad_status
    ON public.agent_runs (squad_id, status);

CREATE INDEX IF NOT EXISTS idx_agent_runs_trigger_message
    ON public.agent_runs (trigger_message_id);

CREATE INDEX IF NOT EXISTS idx_agent_runs_reply_message
    ON public.agent_runs (reply_message_id);

CREATE INDEX IF NOT EXISTS idx_agent_runs_active_status
    ON public.agent_runs (status)
    WHERE status IN ('queued', 'thinking');

-- Least-privilege grants (service_role writes; clients read only)
REVOKE ALL ON public.agent_runs FROM PUBLIC, anon;
GRANT SELECT ON public.agent_runs TO authenticated;
GRANT ALL ON public.agent_runs TO service_role;

-- Row Level Security
ALTER TABLE public.agent_runs ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Squad members can read agent runs" ON public.agent_runs;
CREATE POLICY "Squad members can read agent runs"
    ON public.agent_runs
    FOR SELECT
    TO authenticated
    USING ((select public.is_squad_member(squad_id)));

COMMIT;
