-- ============================================================================
-- Proposed Migration 013: RLS Membership & Admin Helper Functions
-- STATUS: PROPOSED ONLY — DO NOT AUTO-EXECUTE AGAINST LIVE SUPABASE.
--
-- Purpose:
--   Creates idempotent SECURITY DEFINER helper functions used by Synapse agent
--   layer RLS policies (and intended for reuse or replacement by a later Phase 0
--   RLS security migration across core tables):
--     - public.is_squad_member(p_squad_id TEXT)
--     - public.is_squad_admin(p_squad_id TEXT)
--
-- Note on Migration 012:
--   Apply this migration BEFORE 012_create_agent_shadow_logs.sql (and before
--   014-020) so helper functions exist when shadow-log and agent policies run.
--
-- Security Design (per supabase-postgres-best-practices/security-rls-performance):
--   - SECURITY DEFINER prevents RLS recursion when querying public.squad_members.
--   - SET search_path = '' with fully qualified object names blocks search_path
--     hijacking.
--   - Explicitly checks (select auth.uid()) IS NOT NULL and scopes to the
--     caller's own auth.uid() inside the function body.
--   - EXECUTE is revoked from PUBLIC and anon, and granted only to
--     authenticated (required because PostgreSQL checks EXECUTE privilege for
--     the querying role when evaluating RLS policy expressions).
--
-- Risks:
--   - Low. If a later Phase 0 security migration moves these helpers to a
--     private schema, update policies referencing public.is_squad_member/admin
--     or keep thin wrappers here.
--
-- Rollback SQL:
--   BEGIN;
--   DROP FUNCTION IF EXISTS public.is_squad_admin(TEXT);
--   DROP FUNCTION IF EXISTS public.is_squad_member(TEXT);
--   COMMIT;
-- ============================================================================

BEGIN;

CREATE OR REPLACE FUNCTION public.is_squad_member(p_squad_id TEXT)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
  SELECT (select auth.uid()) IS NOT NULL
    AND EXISTS (
      SELECT 1
      FROM public.squad_members sm
      WHERE sm.squad_id = p_squad_id
        AND sm.user_id = (select auth.uid())
    );
$$;

CREATE OR REPLACE FUNCTION public.is_squad_admin(p_squad_id TEXT)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
  SELECT (select auth.uid()) IS NOT NULL
    AND EXISTS (
      SELECT 1
      FROM public.squad_members sm
      WHERE sm.squad_id = p_squad_id
        AND sm.user_id = (select auth.uid())
        AND sm.role IN ('owner', 'admin')
    );
$$;

REVOKE ALL ON FUNCTION public.is_squad_member(TEXT) FROM PUBLIC, anon;
REVOKE ALL ON FUNCTION public.is_squad_admin(TEXT) FROM PUBLIC, anon;

GRANT EXECUTE ON FUNCTION public.is_squad_member(TEXT) TO authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.is_squad_admin(TEXT) TO authenticated, service_role;

COMMIT;
