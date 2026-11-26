-- ============================================================================
-- Proposed Migration 018: Agent Approvals (Human-in-the-Loop Gate)
-- STATUS: PROPOSED ONLY — DO NOT AUTO-EXECUTE AGAINST LIVE SUPABASE.
--
-- Purpose:
--   Human-in-the-loop approval gate for sensitive agent actions. Service role
--   creates 'pending' requests and marks 'expired'; squad members can view
--   requests in their squad; ONLY squad owners/admins can approve or reject
--   non-expired pending requests.
--
-- Dependencies:
--   - public.squads (001), public.profiles (001),
--     public.is_squad_member/admin (013), public.agent_runs (015)
--
-- Security Controls:
--   - Column-level UPDATE grant restricts authenticated owners/admins to
--     (status, approver_user_id, decided_at, decision_note) only — preventing
--     tampering with requested_action, requested_by_agent, or expires_at.
--   - RLS USING restricts updates to pending, non-expired rows.
--   - RLS WITH CHECK enforces approver_user_id = (select auth.uid()),
--     status IN ('approved', 'rejected'), and decided_at IS NOT NULL.
--
-- Risks:
--   - Expired rows stay 'pending' until swept to 'expired' by a worker or
--     scheduled job; RLS USING (expires_at > now()) blocks stale approvals
--     even before the sweep runs.
--
-- Rollback SQL:
--   BEGIN;
--   DROP TABLE IF EXISTS public.agent_approvals;
--   COMMIT;
-- ============================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS public.agent_approvals (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id UUID NOT NULL REFERENCES public.agent_runs(id) ON DELETE CASCADE,
    squad_id TEXT NOT NULL REFERENCES public.squads(id) ON DELETE CASCADE,
    requested_action TEXT NOT NULL CHECK (char_length(trim(requested_action)) > 0),
    requested_by_agent TEXT NOT NULL CHECK (requested_by_agent IN ('tech-lead', 'qa-agent', 'product-mgr')),
    action_payload_hash TEXT,
    approver_user_id UUID REFERENCES public.profiles(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'expired')),
    decision_note TEXT CHECK (decision_note IS NULL OR char_length(decision_note) <= 500),
    expires_at TIMESTAMPTZ NOT NULL DEFAULT (timezone('utc'::text, now()) + interval '15 minutes'),
    decided_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now()),
    CONSTRAINT fk_agent_approvals_run_squad
        FOREIGN KEY (run_id, squad_id) REFERENCES public.agent_runs(id, squad_id) ON DELETE CASCADE,
    CONSTRAINT chk_agent_approvals_state_consistency CHECK (
        (status = 'pending' AND approver_user_id IS NULL AND decided_at IS NULL)
        OR (status = 'expired' AND decided_at IS NULL)
        OR (status IN ('approved', 'rejected') AND approver_user_id IS NOT NULL AND decided_at IS NOT NULL)
    )
);

-- Foreign key & query filter indexes
CREATE INDEX IF NOT EXISTS idx_agent_approvals_run_id
    ON public.agent_approvals (run_id);

CREATE INDEX IF NOT EXISTS idx_agent_approvals_approver_user
    ON public.agent_approvals (approver_user_id);

CREATE INDEX IF NOT EXISTS idx_agent_approvals_squad_created
    ON public.agent_approvals (squad_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_agent_approvals_squad_status
    ON public.agent_approvals (squad_id, status);

CREATE INDEX IF NOT EXISTS idx_agent_approvals_pending_expires
    ON public.agent_approvals (expires_at)
    WHERE status = 'pending';

-- Least-privilege grants (column-scoped UPDATE for authenticated admins only)
REVOKE ALL ON public.agent_approvals FROM PUBLIC, anon;
GRANT SELECT ON public.agent_approvals TO authenticated;
GRANT UPDATE (status, approver_user_id, decided_at, decision_note)
    ON public.agent_approvals TO authenticated;
GRANT ALL ON public.agent_approvals TO service_role;

-- Row Level Security
ALTER TABLE public.agent_approvals ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Squad members can read agent approvals" ON public.agent_approvals;
CREATE POLICY "Squad members can read agent approvals"
    ON public.agent_approvals
    FOR SELECT
    TO authenticated
    USING ((select public.is_squad_member(squad_id)));

DROP POLICY IF EXISTS "Squad admins can decide pending agent approvals" ON public.agent_approvals;
CREATE POLICY "Squad admins can decide pending agent approvals"
    ON public.agent_approvals
    FOR UPDATE
    TO authenticated
    USING (
        (select public.is_squad_admin(squad_id))
        AND status = 'pending'
        AND expires_at > now()
    )
    WITH CHECK (
        (select public.is_squad_admin(squad_id))
        AND status IN ('approved', 'rejected')
        AND approver_user_id = (select auth.uid())
        AND decided_at IS NOT NULL
    );

COMMIT;
