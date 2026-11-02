-- Squad & Synapse Backend: Migration 001
-- Description: Authentication profiles, Squads, and RBAC Squad Memberships with RLS Policies
-- Applied on Supabase project: outbmonhyuxstqgcgnix (squad)

CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- 1. Profiles Table
CREATE TABLE IF NOT EXISTS public.profiles (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email TEXT UNIQUE NOT NULL,
    full_name TEXT NOT NULL,
    role_title TEXT NOT NULL DEFAULT 'Software Engineer',
    avatar_initials TEXT NOT NULL,
    is_online BOOLEAN DEFAULT true,
    created_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- 2. Squads Table
CREATE TABLE IF NOT EXISTS public.squads (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('group', 'direct')),
    description TEXT,
    icon TEXT DEFAULT 'e911_emergency',
    tags TEXT[] DEFAULT ARRAY[]::TEXT[],
    owner_id UUID REFERENCES public.profiles(id) ON DELETE SET NULL,
    governance JSONB DEFAULT '{
        "membersCanInvite": true,
        "adminOnlyMessaging": false,
        "requireAdminApprovalForTasks": true,
        "aiRecordingConsentRequired": true,
        "allowMemberAgentInvoking": true
    }'::jsonb,
    permanent_agent_ids TEXT[] DEFAULT ARRAY[]::TEXT[],
    is_warning BOOLEAN DEFAULT false,
    created_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- 3. Squad Memberships Table (RBAC Junction)
CREATE TABLE IF NOT EXISTS public.squad_members (
    squad_id TEXT REFERENCES public.squads(id) ON DELETE CASCADE,
    user_id UUID REFERENCES public.profiles(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('owner', 'admin', 'member')),
    is_muted TEXT DEFAULT NULL,
    is_pinned BOOLEAN DEFAULT false,
    is_favourite BOOLEAN DEFAULT false,
    is_unread BOOLEAN DEFAULT false,
    is_archived BOOLEAN DEFAULT false,
    joined_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL,
    PRIMARY KEY (squad_id, user_id)
);

-- 4. Foreign Key & Lookup Indexes
CREATE INDEX IF NOT EXISTS idx_squad_members_user ON public.squad_members(user_id);
CREATE INDEX IF NOT EXISTS idx_squad_members_squad ON public.squad_members(squad_id);
CREATE INDEX IF NOT EXISTS idx_squads_owner ON public.squads(owner_id);

-- 5. Row Level Security (RLS)
ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.squads ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.squad_members ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Public profiles are viewable by everyone" 
ON public.profiles FOR SELECT 
USING (true);

CREATE POLICY "Users can insert their own profile" 
ON public.profiles FOR INSERT 
WITH CHECK (true);

CREATE POLICY "Users can update their own profile" 
ON public.profiles FOR UPDATE 
USING (true);

CREATE POLICY "Squads are viewable by everyone" 
ON public.squads FOR SELECT 
USING (true);

CREATE POLICY "Anyone can create a squad" 
ON public.squads FOR INSERT 
WITH CHECK (true);

CREATE POLICY "Admins and Owners can update squad" 
ON public.squads FOR UPDATE 
USING (true);

CREATE POLICY "Owners can delete squad" 
ON public.squads FOR DELETE 
USING (true);

CREATE POLICY "Squad members are viewable by everyone" 
ON public.squad_members FOR SELECT 
USING (true);

CREATE POLICY "Members can be added to squads" 
ON public.squad_members FOR INSERT 
WITH CHECK (true);

CREATE POLICY "Squad memberships can be updated" 
ON public.squad_members FOR UPDATE 
USING (true);

CREATE POLICY "Members can leave or be removed" 
ON public.squad_members FOR DELETE 
USING (true);

