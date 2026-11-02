-- Migration 007: Enable Cross-Device Realtime and User Preferences
-- Description: Adds preferences JSONB to profiles and adds profiles, squads, squad_members to supabase_realtime publication with full replica identity for instant cross-device synchronization.

-- 1. Add preferences column to profiles
ALTER TABLE public.profiles ADD COLUMN IF NOT EXISTS preferences JSONB DEFAULT '{}'::jsonb;

-- 2. Set replica identity full for complete realtime payloads
ALTER TABLE public.squad_members REPLICA IDENTITY FULL;
ALTER TABLE public.squads REPLICA IDENTITY FULL;
ALTER TABLE public.profiles REPLICA IDENTITY FULL;

-- 3. Add tables to supabase_realtime publication
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_publication_tables 
        WHERE pubname = 'supabase_realtime' AND tablename = 'squad_members'
    ) THEN
        ALTER PUBLICATION supabase_realtime ADD TABLE public.squad_members;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_publication_tables 
        WHERE pubname = 'supabase_realtime' AND tablename = 'squads'
    ) THEN
        ALTER PUBLICATION supabase_realtime ADD TABLE public.squads;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_publication_tables 
        WHERE pubname = 'supabase_realtime' AND tablename = 'profiles'
    ) THEN
        ALTER PUBLICATION supabase_realtime ADD TABLE public.profiles;
    END IF;
END $$;

