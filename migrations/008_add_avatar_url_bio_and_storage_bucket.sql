-- Migration 008: Add avatar_url, bio to profiles and configure avatars storage bucket
-- Applied on Supabase project: outbmonhyuxstqgcgnix (squad)

-- 1. Add avatar_url and bio to profiles table
ALTER TABLE public.profiles ADD COLUMN IF NOT EXISTS avatar_url TEXT;
ALTER TABLE public.profiles ADD COLUMN IF NOT EXISTS bio TEXT;

-- 2. Create avatars storage bucket if not exists
INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES (
    'avatars',
    'avatars',
    true,
    5242880,
    ARRAY['image/jpeg', 'image/png', 'image/gif', 'image/webp']
)
ON CONFLICT (id) DO UPDATE SET public = true;

-- 3. Storage RLS policies for avatars bucket
DO $$
BEGIN
    -- Public read policy
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies 
        WHERE tablename = 'objects' AND schemaname = 'storage' AND policyname = 'Public Avatar Read Policy'
    ) THEN
        CREATE POLICY "Public Avatar Read Policy" ON storage.objects
        FOR SELECT USING (bucket_id = 'avatars');
    END IF;

    -- Upload policy
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies 
        WHERE tablename = 'objects' AND schemaname = 'storage' AND policyname = 'Public Avatar Upload Policy'
    ) THEN
        CREATE POLICY "Public Avatar Upload Policy" ON storage.objects
        FOR INSERT WITH CHECK (bucket_id = 'avatars');
    END IF;

    -- Update policy
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies 
        WHERE tablename = 'objects' AND schemaname = 'storage' AND policyname = 'Public Avatar Update Policy'
    ) THEN
        CREATE POLICY "Public Avatar Update Policy" ON storage.objects
        FOR UPDATE USING (bucket_id = 'avatars');
    END IF;

    -- Delete policy
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies 
        WHERE tablename = 'objects' AND schemaname = 'storage' AND policyname = 'Public Avatar Delete Policy'
    ) THEN
        CREATE POLICY "Public Avatar Delete Policy" ON storage.objects
        FOR DELETE USING (bucket_id = 'avatars');
    END IF;
END $$;

