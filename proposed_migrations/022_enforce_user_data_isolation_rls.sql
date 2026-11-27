-- ============================================================================
-- Proposed Migration 022: Enforce User Data Isolation & Private Chat RLS
-- STATUS: PROPOSED ONLY — DO NOT AUTO-EXECUTE AGAINST LIVE SUPABASE.
--
-- Prerequisites:
--   Requires proposed_migrations/013_create_rls_helper_functions.sql:
--     - public.is_squad_member(p_squad_id TEXT)
--     - public.is_squad_admin(p_squad_id TEXT)
--
-- Purpose:
--   Replaces permissive USING (true) / WITH CHECK (true) policies from
--   migrations 001 and 002 with strict auth.uid()-scoped and membership-scoped
--   RLS policies across profiles, squads, squad_members, and messages, and
--   hardens SECURITY DEFINER RPCs from migrations 009 and 011 against
--   caller-supplied user_id spoofing.
-- ============================================================================

BEGIN;

-- 1. Profiles: authenticated read for member lookup; self-only insert/update
DROP POLICY IF EXISTS "Public profiles are viewable by everyone" ON public.profiles;
DROP POLICY IF EXISTS "Users can insert their own profile" ON public.profiles;
DROP POLICY IF EXISTS "Users can update their own profile" ON public.profiles;

CREATE POLICY "Authenticated users can view profiles"
ON public.profiles FOR SELECT
USING ((select auth.uid()) IS NOT NULL);

CREATE POLICY "Users can insert only their own profile"
ON public.profiles FOR INSERT
WITH CHECK ((select auth.uid()) IS NOT NULL AND id = (select auth.uid()));

CREATE POLICY "Users can update only their own profile"
ON public.profiles FOR UPDATE
USING ((select auth.uid()) = id)
WITH CHECK ((select auth.uid()) = id);

-- 2. Squads & Direct Conversations: visible only to verified members/owner
DROP POLICY IF EXISTS "Squads are viewable by everyone" ON public.squads;
DROP POLICY IF EXISTS "Anyone can create a squad" ON public.squads;
DROP POLICY IF EXISTS "Admins and Owners can update squad" ON public.squads;
DROP POLICY IF EXISTS "Owners can delete squad" ON public.squads;

CREATE POLICY "Squads are viewable only by verified members"
ON public.squads FOR SELECT
USING (public.is_squad_member(id) OR owner_id = (select auth.uid()));

CREATE POLICY "Authenticated users can create squads they own"
ON public.squads FOR INSERT
WITH CHECK ((select auth.uid()) IS NOT NULL AND owner_id = (select auth.uid()));

CREATE POLICY "Admins and owners can update their squad"
ON public.squads FOR UPDATE
USING (public.is_squad_admin(id))
WITH CHECK (public.is_squad_admin(id));

CREATE POLICY "Owners can delete their squad"
ON public.squads FOR DELETE
USING (
  EXISTS (
    SELECT 1
    FROM public.squad_members sm
    WHERE sm.squad_id = id
      AND sm.user_id = (select auth.uid())
      AND sm.role = 'owner'
  )
);

-- 3. Squad Memberships: visible only to self or co-members; admin/owner-gated writes;
--    prevents role self-escalation and blocks client-side direct-chat membership insertion.
DROP POLICY IF EXISTS "Squad members are viewable by everyone" ON public.squad_members;
DROP POLICY IF EXISTS "Members can be added to squads" ON public.squad_members;
DROP POLICY IF EXISTS "Squad memberships can be updated" ON public.squad_members;
DROP POLICY IF EXISTS "Members can leave or be removed" ON public.squad_members;

CREATE POLICY "Squad memberships are viewable by members"
ON public.squad_members FOR SELECT
USING (user_id = (select auth.uid()) OR public.is_squad_member(squad_id));

CREATE POLICY "Admins or group owners can add members to group squads"
ON public.squad_members FOR INSERT
WITH CHECK (
  EXISTS (
    SELECT 1
    FROM public.squads s
    WHERE s.id = squad_id
      AND s.type = 'group'
      AND (public.is_squad_admin(squad_id) OR s.owner_id = (select auth.uid()))
  )
);

CREATE POLICY "Users can update own state without role escalation or admins can update roles"
ON public.squad_members FOR UPDATE
USING (user_id = (select auth.uid()) OR public.is_squad_admin(squad_id))
WITH CHECK (
  public.is_squad_admin(squad_id)
  OR (
    user_id = (select auth.uid())
    AND role = (
      SELECT sm.role
      FROM public.squad_members sm
      WHERE sm.squad_id = squad_members.squad_id
        AND sm.user_id = (select auth.uid())
    )
  )
);

CREATE POLICY "Users can leave or admins can remove members"
ON public.squad_members FOR DELETE
USING (user_id = (select auth.uid()) OR public.is_squad_admin(squad_id));

-- 4. Messages: strictly member-scoped; prevents sender spoofing and agent impersonation
DROP POLICY IF EXISTS "Messages are viewable by everyone in squad" ON public.messages;
DROP POLICY IF EXISTS "Users can insert messages" ON public.messages;
DROP POLICY IF EXISTS "Users can update their messages" ON public.messages;
DROP POLICY IF EXISTS "Users can delete messages" ON public.messages;

CREATE POLICY "Messages are viewable only by squad members"
ON public.messages FOR SELECT
USING (public.is_squad_member(squad_id));

CREATE POLICY "Squad members can insert their own non-agent messages"
ON public.messages FOR INSERT
WITH CHECK (
  public.is_squad_member(squad_id)
  AND COALESCE(is_agent, false) = false
  AND sender_id = (select auth.uid())::text
);

CREATE POLICY "Senders or squad admins can update messages"
ON public.messages FOR UPDATE
USING (
  public.is_squad_member(squad_id)
  AND (sender_id = (select auth.uid())::text OR public.is_squad_admin(squad_id))
)
WITH CHECK (
  public.is_squad_member(squad_id)
  AND (sender_id = (select auth.uid())::text OR public.is_squad_admin(squad_id))
);

CREATE POLICY "Senders or squad admins can delete messages"
ON public.messages FOR DELETE
USING (
  public.is_squad_member(squad_id)
  AND (sender_id = (select auth.uid())::text OR public.is_squad_admin(squad_id))
);

-- 5. Harden SECURITY DEFINER RPCs from migrations 009 and 011 against caller spoofing
CREATE OR REPLACE FUNCTION public.delete_message_for_user(
  p_message_id TEXT,
  p_user_id TEXT
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
  v_uid UUID := (select auth.uid());
BEGIN
  IF v_uid IS NULL OR p_user_id IS DISTINCT FROM v_uid::text THEN
    RAISE EXCEPTION 'unauthorized';
  END IF;

  UPDATE public.messages m
  SET deleted_for = (
    SELECT jsonb_agg(DISTINCT to_jsonb(elem))
    FROM (
      SELECT jsonb_array_elements_text(COALESCE(m.deleted_for, '[]'::jsonb)) AS elem
      UNION
      SELECT v_uid::text AS elem
    ) s
  )
  WHERE m.id = p_message_id
    AND public.is_squad_member(m.squad_id);
END;
$$;

CREATE OR REPLACE FUNCTION public.delete_multiple_messages_for_user(
  p_message_ids TEXT[],
  p_user_id TEXT
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
  v_uid UUID := (select auth.uid());
BEGIN
  IF v_uid IS NULL OR p_user_id IS DISTINCT FROM v_uid::text THEN
    RAISE EXCEPTION 'unauthorized';
  END IF;

  UPDATE public.messages m
  SET deleted_for = (
    SELECT jsonb_agg(DISTINCT to_jsonb(elem))
    FROM (
      SELECT jsonb_array_elements_text(COALESCE(m.deleted_for, '[]'::jsonb)) AS elem
      UNION
      SELECT v_uid::text AS elem
    ) s
  )
  WHERE m.id = ANY(p_message_ids)
    AND public.is_squad_member(m.squad_id);
END;
$$;

CREATE OR REPLACE FUNCTION public.mark_messages_as_delivered(
  p_squad_id TEXT,
  p_user_id TEXT,
  p_user_name TEXT DEFAULT 'Member'
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
  v_uid UUID := (select auth.uid());
  now_iso TEXT := to_jsonb(now())#>>'{}';
BEGIN
  IF v_uid IS NULL OR p_user_id IS DISTINCT FROM v_uid::text OR NOT public.is_squad_member(p_squad_id) THEN
    RAISE EXCEPTION 'unauthorized';
  END IF;

  UPDATE public.messages
  SET delivered_to = COALESCE(delivered_to, '[]'::jsonb) || jsonb_build_array(
    jsonb_build_object(
      'user_id', v_uid::text,
      'user_name', p_user_name,
      'delivered_at', now_iso
    )
  )
  WHERE squad_id = p_squad_id
    AND sender_id != v_uid::text
    AND NOT EXISTS (
      SELECT 1
      FROM jsonb_array_elements(COALESCE(delivered_to, '[]'::jsonb)) elem
      WHERE elem->>'user_id' = v_uid::text
    );
END;
$$;

CREATE OR REPLACE FUNCTION public.mark_messages_as_read(
  p_squad_id TEXT,
  p_user_id TEXT,
  p_user_name TEXT DEFAULT 'Member'
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
  v_uid UUID := (select auth.uid());
  now_iso TEXT := to_jsonb(now())#>>'{}';
BEGIN
  IF v_uid IS NULL OR p_user_id IS DISTINCT FROM v_uid::text OR NOT public.is_squad_member(p_squad_id) THEN
    RAISE EXCEPTION 'unauthorized';
  END IF;

  UPDATE public.messages
  SET read_by = COALESCE(read_by, '[]'::jsonb) || jsonb_build_array(
    jsonb_build_object(
      'user_id', v_uid::text,
      'user_name', p_user_name,
      'read_at', now_iso
    )
  )
  WHERE squad_id = p_squad_id
    AND sender_id != v_uid::text
    AND NOT EXISTS (
      SELECT 1
      FROM jsonb_array_elements(COALESCE(read_by, '[]'::jsonb)) elem
      WHERE elem->>'user_id' = v_uid::text
    );
END;
$$;

CREATE OR REPLACE FUNCTION public.mark_squad_as_read(
  p_squad_id TEXT,
  p_user_id UUID,
  p_last_message_id TEXT DEFAULT NULL,
  p_last_message_time TIMESTAMPTZ DEFAULT timezone('utc'::text, now())
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
  v_uid UUID := (select auth.uid());
BEGIN
  IF v_uid IS NULL OR p_user_id IS DISTINCT FROM v_uid OR NOT public.is_squad_member(p_squad_id) THEN
    RAISE EXCEPTION 'unauthorized';
  END IF;

  UPDATE public.squad_members
  SET
    last_read_at = GREATEST(COALESCE(last_read_at, '1970-01-01'::timestamptz), p_last_message_time),
    last_read_message_id = COALESCE(p_last_message_id, last_read_message_id),
    is_unread = false
  WHERE squad_id = p_squad_id
    AND user_id = v_uid;
END;
$$;

REVOKE ALL ON FUNCTION public.delete_message_for_user(TEXT, TEXT) FROM PUBLIC, anon;
REVOKE ALL ON FUNCTION public.delete_multiple_messages_for_user(TEXT[], TEXT) FROM PUBLIC, anon;
REVOKE ALL ON FUNCTION public.mark_messages_as_delivered(TEXT, TEXT, TEXT) FROM PUBLIC, anon;
REVOKE ALL ON FUNCTION public.mark_messages_as_read(TEXT, TEXT, TEXT) FROM PUBLIC, anon;
REVOKE ALL ON FUNCTION public.mark_squad_as_read(TEXT, UUID, TEXT, TIMESTAMPTZ) FROM PUBLIC, anon;

GRANT EXECUTE ON FUNCTION public.delete_message_for_user(TEXT, TEXT) TO authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.delete_multiple_messages_for_user(TEXT[], TEXT) TO authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.mark_messages_as_delivered(TEXT, TEXT, TEXT) TO authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.mark_messages_as_read(TEXT, TEXT, TEXT) TO authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.mark_squad_as_read(TEXT, UUID, TEXT, TIMESTAMPTZ) TO authenticated, service_role;

COMMIT;
