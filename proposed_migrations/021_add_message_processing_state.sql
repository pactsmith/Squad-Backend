-- ============================================================================
-- Proposed Migration 021: Durable Message Workflow Processing State & Fenced RPCs
-- STATUS: PROPOSED ONLY — DO NOT AUTO-EXECUTE AGAINST LIVE SUPABASE.
--
-- Purpose:
--   Adds durable per-message workflow state, lease, fencing token, attempt
--   counter, and error classification columns to public.messages, along with
--   atomic, lease-fenced PostgreSQL RPCs for claim/reclaim, lease renewal,
--   fenced agent reply persistence, and fenced completion/failure.
--
-- Rollback SQL:
--   BEGIN;
--   DROP FUNCTION IF EXISTS public.finish_message_workflow(TEXT, UUID, TEXT, BOOLEAN, TEXT, TEXT);
--   DROP FUNCTION IF EXISTS public.persist_agent_reply_fenced(TEXT, UUID, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, JSONB);
--   DROP FUNCTION IF EXISTS public.renew_message_workflow_lease(TEXT, UUID, INTEGER);
--   DROP FUNCTION IF EXISTS public.claim_message_workflow(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, JSONB, BOOLEAN, UUID, INTEGER, INTEGER);
--   DROP INDEX IF EXISTS public.idx_messages_active_workflow_lease;
--   ALTER TABLE public.messages
--     DROP COLUMN IF EXISTS workflow_updated_at,
--     DROP COLUMN IF EXISTS workflow_error_code,
--     DROP COLUMN IF EXISTS workflow_error_class,
--     DROP COLUMN IF EXISTS workflow_retryable,
--     DROP COLUMN IF EXISTS workflow_attempts,
--     DROP COLUMN IF EXISTS workflow_lease_until,
--     DROP COLUMN IF EXISTS workflow_claim_token,
--     DROP COLUMN IF EXISTS workflow_status;
--   COMMIT;
-- ============================================================================

BEGIN;

-- 1. Preserve ordinary message semantics: default workflow_status = 'completed'
ALTER TABLE public.messages
  ADD COLUMN IF NOT EXISTS workflow_status TEXT NOT NULL DEFAULT 'completed',
  ADD COLUMN IF NOT EXISTS workflow_claim_token UUID,
  ADD COLUMN IF NOT EXISTS workflow_lease_until TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS workflow_attempts INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS workflow_retryable BOOLEAN NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS workflow_error_class TEXT,
  ADD COLUMN IF NOT EXISTS workflow_error_code TEXT,
  ADD COLUMN IF NOT EXISTS workflow_updated_at TIMESTAMPTZ NOT NULL DEFAULT pg_catalog.timezone('utc'::text, pg_catalog.now());

-- Enforce required defaults, backfill NULLs, NOT NULL, and named CHECK constraints
-- even if any workflow_* column partially pre-existed before this migration.
UPDATE public.messages SET workflow_status = 'completed' WHERE workflow_status IS NULL;
UPDATE public.messages SET workflow_attempts = 0 WHERE workflow_attempts IS NULL;
UPDATE public.messages SET workflow_retryable = false WHERE workflow_retryable IS NULL;
UPDATE public.messages
  SET workflow_updated_at = pg_catalog.timezone('utc'::text, pg_catalog.now())
  WHERE workflow_updated_at IS NULL;

ALTER TABLE public.messages
  ALTER COLUMN workflow_status SET DEFAULT 'completed',
  ALTER COLUMN workflow_status SET NOT NULL,
  ALTER COLUMN workflow_attempts SET DEFAULT 0,
  ALTER COLUMN workflow_attempts SET NOT NULL,
  ALTER COLUMN workflow_retryable SET DEFAULT false,
  ALTER COLUMN workflow_retryable SET NOT NULL,
  ALTER COLUMN workflow_updated_at SET DEFAULT pg_catalog.timezone('utc'::text, pg_catalog.now()),
  ALTER COLUMN workflow_updated_at SET NOT NULL;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_catalog.pg_constraint
    WHERE conrelid = 'public.messages'::regclass AND conname = 'chk_messages_workflow_status'
  ) THEN
    ALTER TABLE public.messages
      ADD CONSTRAINT chk_messages_workflow_status
      CHECK (workflow_status IN ('pending', 'processing', 'completed', 'failed'));
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_catalog.pg_constraint
    WHERE conrelid = 'public.messages'::regclass AND conname = 'chk_messages_workflow_attempts'
  ) THEN
    ALTER TABLE public.messages
      ADD CONSTRAINT chk_messages_workflow_attempts
      CHECK (workflow_attempts >= 0);
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_catalog.pg_constraint
    WHERE conrelid = 'public.messages'::regclass AND conname = 'chk_messages_workflow_error_class'
  ) THEN
    ALTER TABLE public.messages
      ADD CONSTRAINT chk_messages_workflow_error_class
      CHECK (workflow_error_class IS NULL OR workflow_error_class IN ('transient', 'permanent', 'configuration'));
  END IF;
END;
$$;

CREATE INDEX IF NOT EXISTS idx_messages_active_workflow_lease
  ON public.messages (workflow_lease_until)
  WHERE workflow_status = 'processing';

-- 2. Atomic claim / reclaim RPC
CREATE OR REPLACE FUNCTION public.claim_message_workflow(
  p_id TEXT,
  p_squad_id TEXT,
  p_sender_id TEXT,
  p_sender_name TEXT,
  p_role_title TEXT,
  p_text TEXT,
  p_type TEXT,
  p_reply_to JSONB,
  p_forwarded BOOLEAN,
  p_claim_token UUID,
  p_lease_seconds INTEGER DEFAULT 60,
  p_max_attempts INTEGER DEFAULT 5
)
RETURNS TABLE (
  outcome TEXT,
  message_row JSONB
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
  v_now TIMESTAMPTZ := pg_catalog.clock_timestamp();
  v_lease TIMESTAMPTZ;
  v_row public.messages%ROWTYPE;
BEGIN
  IF p_id IS NULL OR pg_catalog.btrim(p_id) = '' THEN
    RAISE EXCEPTION 'p_id must be non-empty';
  END IF;
  IF p_squad_id IS NULL OR pg_catalog.btrim(p_squad_id) = '' THEN
    RAISE EXCEPTION 'p_squad_id must be non-empty';
  END IF;
  IF p_sender_id IS NULL OR pg_catalog.btrim(p_sender_id) = '' THEN
    RAISE EXCEPTION 'p_sender_id must be non-empty';
  END IF;
  IF p_claim_token IS NULL THEN
    RAISE EXCEPTION 'p_claim_token must not be null';
  END IF;
  IF p_lease_seconds IS NULL OR p_lease_seconds < 5 OR p_lease_seconds > 300 THEN
    RAISE EXCEPTION 'p_lease_seconds must be between 5 and 300';
  END IF;
  IF p_max_attempts IS NULL OR p_max_attempts < 1 OR p_max_attempts > 5 THEN
    RAISE EXCEPTION 'p_max_attempts must be between 1 and 5';
  END IF;

  v_lease := v_now + pg_catalog.make_interval(secs => p_lease_seconds);

  INSERT INTO public.messages (
    id, squad_id, sender_id, sender_name, role_title, text, type,
    is_agent, agent_id, reactions, reply_to, forwarded,
    workflow_status, workflow_claim_token, workflow_lease_until,
    workflow_attempts, workflow_retryable, workflow_error_class,
    workflow_error_code, workflow_updated_at
  )
  VALUES (
    p_id, p_squad_id, p_sender_id, p_sender_name, p_role_title, p_text, p_type,
    false, NULL, '{}'::jsonb, p_reply_to, COALESCE(p_forwarded, false),
    CASE WHEN p_type = 'message' THEN 'processing' ELSE 'completed' END,
    CASE WHEN p_type = 'message' THEN p_claim_token ELSE NULL END,
    CASE WHEN p_type = 'message' THEN v_lease ELSE NULL END,
    CASE WHEN p_type = 'message' THEN 1 ELSE 0 END,
    false, NULL, NULL, v_now
  )
  ON CONFLICT (id) DO UPDATE
  SET
    workflow_status = 'processing',
    workflow_claim_token = p_claim_token,
    workflow_lease_until = v_lease,
    workflow_attempts = public.messages.workflow_attempts + 1,
    workflow_retryable = false,
    workflow_error_class = NULL,
    workflow_error_code = NULL,
    workflow_updated_at = v_now
  WHERE
    public.messages.squad_id = p_squad_id
    AND public.messages.sender_id = p_sender_id
    AND public.messages.type = 'message'
    AND public.messages.workflow_attempts < p_max_attempts
    AND (
      public.messages.workflow_status = 'pending'
      OR (public.messages.workflow_status = 'failed' AND public.messages.workflow_retryable = true)
      OR (
        public.messages.workflow_status = 'processing'
        AND public.messages.workflow_lease_until IS NOT NULL
        AND public.messages.workflow_lease_until <= v_now
      )
    )
  RETURNING * INTO v_row;

  IF FOUND THEN
    RETURN QUERY SELECT 'claimed'::TEXT, pg_catalog.to_jsonb(v_row);
    RETURN;
  END IF;

  SELECT * INTO v_row FROM public.messages WHERE id = p_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'claim_message_workflow invariant failure for id=%', p_id;
  END IF;

  IF v_row.squad_id <> p_squad_id OR v_row.sender_id <> p_sender_id THEN
    RETURN QUERY SELECT 'conflict'::TEXT, pg_catalog.to_jsonb(v_row);
  ELSIF v_row.workflow_status = 'completed' THEN
    RETURN QUERY SELECT 'already_completed'::TEXT, pg_catalog.to_jsonb(v_row);
  ELSIF v_row.workflow_status = 'processing' AND v_row.workflow_lease_until IS NOT NULL AND v_row.workflow_lease_until > v_now THEN
    RETURN QUERY SELECT 'in_flight'::TEXT, pg_catalog.to_jsonb(v_row);
  ELSIF v_row.workflow_status = 'failed' AND v_row.workflow_retryable = false THEN
    RETURN QUERY SELECT 'non_retryable'::TEXT, pg_catalog.to_jsonb(v_row);
  ELSE
    RETURN QUERY SELECT 'exhausted'::TEXT, pg_catalog.to_jsonb(v_row);
  END IF;
END;
$$;

-- 3. Lease renewal RPC (cannot revive expired claim)
CREATE OR REPLACE FUNCTION public.renew_message_workflow_lease(
  p_id TEXT,
  p_claim_token UUID,
  p_lease_seconds INTEGER DEFAULT 60
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
  v_now TIMESTAMPTZ := pg_catalog.clock_timestamp();
  v_updated INTEGER;
BEGIN
  IF p_claim_token IS NULL OR p_lease_seconds IS NULL OR p_lease_seconds < 5 OR p_lease_seconds > 300 THEN
    RETURN false;
  END IF;

  UPDATE public.messages
  SET
    workflow_lease_until = v_now + pg_catalog.make_interval(secs => p_lease_seconds),
    workflow_updated_at = v_now
  WHERE id = p_id
    AND workflow_status = 'processing'
    AND workflow_claim_token = p_claim_token
    AND workflow_lease_until IS NOT NULL
    AND workflow_lease_until > v_now;

  GET DIAGNOSTICS v_updated = ROW_COUNT;
  RETURN v_updated = 1;
END;
$$;

-- 4. Fenced agent reply persistence RPC (locks trigger row + verifies token & unexpired lease)
CREATE OR REPLACE FUNCTION public.persist_agent_reply_fenced(
  p_trigger_message_id TEXT,
  p_claim_token UUID,
  p_reply_id TEXT,
  p_squad_id TEXT,
  p_sender_id TEXT,
  p_sender_name TEXT,
  p_role_title TEXT,
  p_text TEXT,
  p_agent_id TEXT,
  p_agent_type TEXT,
  p_reply_to JSONB
)
RETURNS TABLE (
  persisted BOOLEAN,
  reason TEXT,
  reply_row JSONB
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
  v_now TIMESTAMPTZ := pg_catalog.clock_timestamp();
  v_trigger_ok INTEGER;
  v_reply public.messages%ROWTYPE;
BEGIN
  IF p_claim_token IS NULL THEN
    RETURN QUERY SELECT false, 'missing_claim_token'::TEXT, NULL::JSONB;
    RETURN;
  END IF;

  SELECT 1 INTO v_trigger_ok
  FROM public.messages
  WHERE id = p_trigger_message_id
    AND squad_id = p_squad_id
    AND workflow_status = 'processing'
    AND workflow_claim_token = p_claim_token
    AND workflow_lease_until IS NOT NULL
    AND workflow_lease_until > v_now
  FOR UPDATE;

  IF NOT FOUND THEN
    RETURN QUERY SELECT false, 'stale_or_expired_lease'::TEXT, NULL::JSONB;
    RETURN;
  END IF;

  INSERT INTO public.messages (
    id, squad_id, sender_id, sender_name, role_title, text, type,
    is_agent, agent_id, agent_type, tool_used, reactions, reply_to,
    workflow_status
  )
  VALUES (
    p_reply_id, p_squad_id, p_sender_id, p_sender_name, p_role_title, p_text, 'message',
    true, p_agent_id, p_agent_type, NULL, '{}'::jsonb, p_reply_to,
    'completed'
  )
  ON CONFLICT (id) DO NOTHING;

  SELECT * INTO v_reply FROM public.messages WHERE id = p_reply_id;
  RETURN QUERY SELECT true, 'persisted_or_existing'::TEXT, pg_catalog.to_jsonb(v_reply);
END;
$$;

-- 5. Fenced workflow completion / failure RPC
CREATE OR REPLACE FUNCTION public.finish_message_workflow(
  p_id TEXT,
  p_claim_token UUID,
  p_new_status TEXT,
  p_retryable BOOLEAN DEFAULT false,
  p_error_class TEXT DEFAULT NULL,
  p_error_code TEXT DEFAULT NULL
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
  v_now TIMESTAMPTZ := pg_catalog.clock_timestamp();
  v_updated INTEGER;
BEGIN
  IF p_claim_token IS NULL OR p_new_status NOT IN ('completed', 'failed') THEN
    RETURN false;
  END IF;
  IF p_new_status = 'completed' AND (p_error_class IS NOT NULL OR p_retryable = true) THEN
    RETURN false;
  END IF;
  IF p_new_status = 'failed' AND p_error_class NOT IN ('transient', 'permanent', 'configuration') THEN
    RETURN false;
  END IF;

  UPDATE public.messages
  SET
    workflow_status = p_new_status,
    workflow_claim_token = NULL,
    workflow_lease_until = NULL,
    workflow_retryable = CASE WHEN p_new_status = 'completed' THEN false ELSE p_retryable END,
    workflow_error_class = CASE WHEN p_new_status = 'completed' THEN NULL ELSE p_error_class END,
    workflow_error_code = CASE WHEN p_new_status = 'completed' THEN NULL ELSE p_error_code END,
    workflow_updated_at = v_now
  WHERE id = p_id
    AND workflow_status = 'processing'
    AND workflow_claim_token = p_claim_token
    AND workflow_lease_until IS NOT NULL
    AND workflow_lease_until > v_now;

  GET DIAGNOSTICS v_updated = ROW_COUNT;
  RETURN v_updated = 1;
END;
$$;

-- 6. Least-privilege RPC execution grants
REVOKE ALL ON FUNCTION public.claim_message_workflow(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, JSONB, BOOLEAN, UUID, INTEGER, INTEGER) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.claim_message_workflow(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, JSONB, BOOLEAN, UUID, INTEGER, INTEGER) TO service_role;

REVOKE ALL ON FUNCTION public.renew_message_workflow_lease(TEXT, UUID, INTEGER) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.renew_message_workflow_lease(TEXT, UUID, INTEGER) TO service_role;

REVOKE ALL ON FUNCTION public.persist_agent_reply_fenced(TEXT, UUID, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, JSONB) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.persist_agent_reply_fenced(TEXT, UUID, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, JSONB) TO service_role;

REVOKE ALL ON FUNCTION public.finish_message_workflow(TEXT, UUID, TEXT, BOOLEAN, TEXT, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.finish_message_workflow(TEXT, UUID, TEXT, BOOLEAN, TEXT, TEXT) TO service_role;

COMMIT;
