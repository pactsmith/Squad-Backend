-- ============================================================================
-- Proposed Migration 019: Agent Feedback Table
-- STATUS: PROPOSED ONLY — DO NOT AUTO-EXECUTE AGAINST LIVE SUPABASE.
--
-- Purpose:
--   Stores user feedback (up/down/dismiss + optional short reason) on agent
--   messages, enforced at one row per user per message.
--
-- Dependencies:
--   - public.messages (002), public.squads (001), public.profiles (001),
--     public.is_squad_member (013)
--
-- Risks:
--   - INSERT policy verifies the target message belongs to the same squad and
--     has is_agent = true; clients cannot attach feedback to human messages or
--     cross-squad messages.
--   - Squad members can read feedback in their squad; consider restricting
--     SELECT to user_id = (select auth.uid()) OR is_squad_admin(squad_id) if
--     individual user reasons should be private from peers.
--
-- Rollback SQL:
--   BEGIN;
--   DROP TABLE IF EXISTS public.agent_feedback;
--   COMMIT;
-- ============================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS public.agent_feedback (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    message_id TEXT NOT NULL REFERENCES public.messages(id) ON DELETE CASCADE,
    squad_id TEXT NOT NULL REFERENCES public.squads(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL CHECK (agent_id IN ('tech-lead', 'qa-agent', 'product-mgr')),
    rating TEXT NOT NULL CHECK (rating IN ('up', 'down', 'dismiss')),
    reason TEXT CHECK (reason IS NULL OR char_length(reason) <= 500),
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now()),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now()),
    CONSTRAINT uq_agent_feedback_message_user UNIQUE (message_id, user_id)
);

-- Foreign key & analytics indexes (uq_agent_feedback_message_user covers message_id)
CREATE INDEX IF NOT EXISTS idx_agent_feedback_squad_created
    ON public.agent_feedback (squad_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_agent_feedback_user_id
    ON public.agent_feedback (user_id);

CREATE INDEX IF NOT EXISTS idx_agent_feedback_squad_agent_rating
    ON public.agent_feedback (squad_id, agent_id, rating);

-- Least-privilege grants
REVOKE ALL ON public.agent_feedback FROM PUBLIC, anon;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.agent_feedback TO authenticated;
GRANT ALL ON public.agent_feedback TO service_role;

-- Row Level Security
ALTER TABLE public.agent_feedback ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Squad members can read agent feedback" ON public.agent_feedback;
CREATE POLICY "Squad members can read agent feedback"
    ON public.agent_feedback
    FOR SELECT
    TO authenticated
    USING ((select public.is_squad_member(squad_id)));

DROP POLICY IF EXISTS "Users can insert own agent feedback in their squads" ON public.agent_feedback;
CREATE POLICY "Users can insert own agent feedback in their squads"
    ON public.agent_feedback
    FOR INSERT
    TO authenticated
    WITH CHECK (
        user_id = (select auth.uid())
        AND (select public.is_squad_member(squad_id))
        AND EXISTS (
            SELECT 1
            FROM public.messages m
            WHERE m.id = agent_feedback.message_id
              AND m.squad_id = agent_feedback.squad_id
              AND m.is_agent = true
        )
    );

DROP POLICY IF EXISTS "Users can update own agent feedback" ON public.agent_feedback;
CREATE POLICY "Users can update own agent feedback"
    ON public.agent_feedback
    FOR UPDATE
    TO authenticated
    USING (
        user_id = (select auth.uid())
        AND (select public.is_squad_member(squad_id))
    )
    WITH CHECK (
        user_id = (select auth.uid())
        AND (select public.is_squad_member(squad_id))
    );

DROP POLICY IF EXISTS "Users can delete own agent feedback" ON public.agent_feedback;
CREATE POLICY "Users can delete own agent feedback"
    ON public.agent_feedback
    FOR DELETE
    TO authenticated
    USING (
        user_id = (select auth.uid())
        AND (select public.is_squad_member(squad_id))
    );

COMMIT;
