-- Migration 010: Add last_seen_at column to profiles for real-time online/offline and last-seen status tracking
ALTER TABLE public.profiles 
ADD COLUMN IF NOT EXISTS last_seen_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now());

-- Ensure indexes on last_seen_at and is_online for performant presence and last seen queries
CREATE INDEX IF NOT EXISTS idx_profiles_last_seen_at ON public.profiles(last_seen_at DESC);
CREATE INDEX IF NOT EXISTS idx_profiles_is_online ON public.profiles(is_online);

