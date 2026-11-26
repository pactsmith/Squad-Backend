-- ============================================================================
-- Proposed Migration 014: Squad Agent Settings Table
-- STATUS: PROPOSED ONLY — DO NOT AUTO-EXECUTE AGAINST LIVE SUPABASE.
--
-- Purpose:
--   Per-squad, per-agent configuration overrides (enabled state, chattiness
--   tier, wait window, rate limit, cooldown) layered on top of code-defined
--   agent profiles (tech-lead, qa-agent, product-mgr).
--
-- Dependencies:
--   - public.squads (001), public.profiles (001), public.is_squad_member/admin (013)
--
-- Risks:
--   - Expanding the agent roster beyond ('tech-lead', 'qa-agent', 'product-mgr')
--     requires updating the agent_id CHECK constraint (or introducing a catalog).
--   - Squad owners/admins can update settings directly; clients cannot delete
--     settings rows (use enabled = false or chattiness = 'silent').
--
-- Rollback SQL:
--   BEGIN;
--   DROP TABLE IF EXISTS public.squad_agent_settings;
--   COMMIT;
-- ============================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS public.squad_agent_settings (
    squad_id TEXT NOT NULL REFERENCES public.squads(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL CHECK (agent_id IN ('tech-lead', 'qa-agent', 'product-mgr')),
    enabled BOOLEAN NOT NULL DEFAULT true,
    chattiness TEXT NOT NULL DEFAULT 'balanced'
        CHECK (chattiness IN ('silent', 'balanced', 'proactive')),
    wait_before_speaking_sec DOUBLE PRECISION
        CHECK (wait_before_speaking_sec IS NULL OR (wait_before_speaking_sec >= 0 AND wait_before_speaking_sec <= 300)),
    max_msgs_per_10min INTEGER
        CHECK (max_msgs_per_10min IS NULL OR (max_msgs_per_10min >= 0 AND max_msgs_per_10min <= 100)),
    cooldown_sec DOUBLE PRECISION
        CHECK (cooldown_sec IS NULL OR (cooldown_sec >= 0 AND cooldown_sec <= 3600)),
    updated_by UUID REFERENCES public.profiles(id) ON DELETE SET NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now()),
    PRIMARY KEY (squad_id, agent_id)
);

-- Foreign key & lookup indexes
CREATE INDEX IF NOT EXISTS idx_squad_agent_settings_updated_by
    ON public.squad_agent_settings (updated_by);

-- Least-privilege grants
REVOKE ALL ON public.squad_agent_settings FROM PUBLIC, anon;
GRANT SELECT, INSERT, UPDATE ON public.squad_agent_settings TO authenticated;
GRANT ALL ON public.squad_agent_settings TO service_role;

-- Row Level Security
ALTER TABLE public.squad_agent_settings ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Squad members can read squad agent settings" ON public.squad_agent_settings;
CREATE POLICY "Squad members can read squad agent settings"
    ON public.squad_agent_settings
    FOR SELECT
    TO authenticated
    USING ((select public.is_squad_member(squad_id)));

DROP POLICY IF EXISTS "Squad admins can insert squad agent settings" ON public.squad_agent_settings;
CREATE POLICY "Squad admins can insert squad agent settings"
    ON public.squad_agent_settings
    FOR INSERT
    TO authenticated
    WITH CHECK (
        (select public.is_squad_admin(squad_id))
        AND (updated_by IS NULL OR updated_by = (select auth.uid()))
    );

DROP POLICY IF EXISTS "Squad admins can update squad agent settings" ON public.squad_agent_settings;
CREATE POLICY "Squad admins can update squad agent settings"
    ON public.squad_agent_settings
    FOR UPDATE
    TO authenticated
    USING ((select public.is_squad_admin(squad_id)))
    WITH CHECK (
        (select public.is_squad_admin(squad_id))
        AND (updated_by IS NULL OR updated_by = (select auth.uid()))
    );

COMMIT;
