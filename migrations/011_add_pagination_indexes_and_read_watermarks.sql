-- Squad & Synapse Backend: Migration 011
-- Description: Scalable Message Cursor Pagination Indexes and O(1) Read Watermark Architecture
-- Applied on Supabase project: outbmonhyuxstqgcgnix (squad)

-- 1. High-Performance Composite Index for Cursor-Based Pagination
-- Optimizes queries: WHERE squad_id = $1 AND created_at < $cursor ORDER BY created_at DESC LIMIT $limit
CREATE INDEX IF NOT EXISTS idx_messages_squad_created_desc 
ON public.messages (squad_id, created_at DESC);

-- 2. Secondary Index for Sender Timelines and Outbox Queries
CREATE INDEX IF NOT EXISTS idx_messages_sender_created 
ON public.messages (sender_id, created_at DESC);

-- 3. Watermark Columns on squad_members for O(1) Read and Delivery Tracking
-- Eliminates high-contention row-level JSONB updates on the messages table
ALTER TABLE public.squad_members 
ADD COLUMN IF NOT EXISTS last_read_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()),
ADD COLUMN IF NOT EXISTS last_read_message_id TEXT DEFAULT NULL,
ADD COLUMN IF NOT EXISTS last_delivered_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now());

-- 4. Composite Index for Read Watermarks and Unread Counting
CREATE INDEX IF NOT EXISTS idx_squad_members_read_watermark 
ON public.squad_members (squad_id, user_id, last_read_at);

-- 5. Atomic Stored Procedure: mark_squad_as_read
-- Updates member's read watermark in O(1) time without acquiring locks on message rows
CREATE OR REPLACE FUNCTION public.mark_squad_as_read(
  p_squad_id TEXT,
  p_user_id UUID,
  p_last_message_id TEXT DEFAULT NULL,
  p_last_message_time TIMESTAMPTZ DEFAULT timezone('utc'::text, now())
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
BEGIN
  UPDATE public.squad_members
  SET 
    last_read_at = GREATEST(COALESCE(last_read_at, '1970-01-01'::timestamptz), p_last_message_time),
    last_read_message_id = COALESCE(p_last_message_id, last_read_message_id),
    is_unread = false
  WHERE squad_id = p_squad_id AND user_id = p_user_id;
END;
$$;
