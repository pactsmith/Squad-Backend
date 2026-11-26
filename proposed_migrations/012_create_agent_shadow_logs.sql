-- Proposed Migration 012: Agent Orchestrator Shadow Decision Logs
-- STATUS: PROPOSED ONLY — DO NOT AUTO-EXECUTE AGAINST LIVE SUPABASE.
-- Review required before applying to Squad-Backend / Supabase project.

CREATE TABLE IF NOT EXISTS public.agent_decision_shadow_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    squad_id TEXT REFERENCES public.squads(id) ON DELETE CASCADE NOT NULL,
    message_id TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    intent TEXT NOT NULL DEFAULT 'unknown',
    scores JSONB NOT NULL DEFAULT '{}'::jsonb,
    chosen_mode TEXT NOT NULL CHECK (chosen_mode IN ('none', 'react', 'suggest', 'reply', 'interrupt')),
    agent_id TEXT,
    reason TEXT NOT NULL,
    latency_ms DOUBLE PRECISION NOT NULL CHECK (latency_ms >= 0),
    created_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_agent_shadow_logs_squad_created
    ON public.agent_decision_shadow_logs (squad_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_agent_shadow_logs_message_id
    ON public.agent_decision_shadow_logs (message_id);

-- Strict RLS: service role / backend audit readers only; never public anon readable
ALTER TABLE public.agent_decision_shadow_logs ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Deny direct client reads on agent shadow logs"
    ON public.agent_decision_shadow_logs
    FOR SELECT
    USING (false);
