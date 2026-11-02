-- Squad & Synapse Backend: Migration 009
-- Description: WhatsApp messaging features (delivery/read tracking, per-user deletion, pinning, starring) and RPC functions
-- Applied on Supabase project: outbmonhyuxstqgcgnix (squad)

-- 1. Add WhatsApp messaging metadata columns to messages table
ALTER TABLE public.messages ADD COLUMN IF NOT EXISTS reply_to JSONB DEFAULT NULL;
ALTER TABLE public.messages ADD COLUMN IF NOT EXISTS is_pinned BOOLEAN DEFAULT false;
ALTER TABLE public.messages ADD COLUMN IF NOT EXISTS is_starred BOOLEAN DEFAULT false;
ALTER TABLE public.messages ADD COLUMN IF NOT EXISTS forwarded BOOLEAN DEFAULT false;
ALTER TABLE public.messages ADD COLUMN IF NOT EXISTS deleted_for JSONB DEFAULT '[]'::jsonb;
ALTER TABLE public.messages ADD COLUMN IF NOT EXISTS read_by JSONB DEFAULT '[]'::jsonb;
ALTER TABLE public.messages ADD COLUMN IF NOT EXISTS delivered_to JSONB DEFAULT '[]'::jsonb;

-- 2. Function: delete_message_for_user
CREATE OR REPLACE FUNCTION public.delete_message_for_user(
  p_message_id TEXT,
  p_user_id TEXT
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
BEGIN
  UPDATE public.messages
  SET deleted_for = (
    SELECT jsonb_agg(DISTINCT to_jsonb(elem))
    FROM (
      SELECT jsonb_array_elements_text(COALESCE(deleted_for, '[]'::jsonb)) AS elem
      UNION
      SELECT p_user_id AS elem
    ) s
  )
  WHERE id = p_message_id;
END;
$$;

-- 3. Function: delete_multiple_messages_for_user
CREATE OR REPLACE FUNCTION public.delete_multiple_messages_for_user(
  p_message_ids TEXT[],
  p_user_id TEXT
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
BEGIN
  UPDATE public.messages
  SET deleted_for = (
    SELECT jsonb_agg(DISTINCT to_jsonb(elem))
    FROM (
      SELECT jsonb_array_elements_text(COALESCE(deleted_for, '[]'::jsonb)) AS elem
      UNION
      SELECT p_user_id AS elem
    ) s
  )
  WHERE id = ANY(p_message_ids);
END;
$$;

-- 4. Function: mark_messages_as_delivered
CREATE OR REPLACE FUNCTION public.mark_messages_as_delivered(
  p_squad_id TEXT,
  p_user_id TEXT,
  p_user_name TEXT DEFAULT 'Member'
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
  now_iso TEXT := to_jsonb(now())#>>'{}';
BEGIN
  UPDATE public.messages
  SET delivered_to = COALESCE(delivered_to, '[]'::jsonb) || jsonb_build_array(
    jsonb_build_object(
      'user_id', p_user_id,
      'user_name', p_user_name,
      'delivered_at', now_iso
    )
  )
  WHERE squad_id = p_squad_id
    AND sender_id != p_user_id
    AND NOT (
      EXISTS (
        SELECT 1 
        FROM jsonb_array_elements(COALESCE(delivered_to, '[]'::jsonb)) elem 
        WHERE elem->>'user_id' = p_user_id
      )
    );
END;
$$;

-- 5. Function: mark_messages_as_read
CREATE OR REPLACE FUNCTION public.mark_messages_as_read(
  p_squad_id TEXT,
  p_user_id TEXT,
  p_user_name TEXT DEFAULT 'Member'
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
  now_iso TEXT := to_jsonb(now())#>>'{}';
BEGIN
  UPDATE public.messages
  SET read_by = COALESCE(read_by, '[]'::jsonb) || jsonb_build_array(
    jsonb_build_object(
      'user_id', p_user_id,
      'user_name', p_user_name,
      'read_at', now_iso
    )
  )
  WHERE squad_id = p_squad_id
    AND sender_id != p_user_id
    AND NOT (
      EXISTS (
        SELECT 1 
        FROM jsonb_array_elements(COALESCE(read_by, '[]'::jsonb)) elem 
        WHERE elem->>'user_id' = p_user_id
      )
    );
END;
$$;

