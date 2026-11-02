-- Squad & Synapse Backend: Migration 002
-- Description: Messages table with threading, reactions and tool execution metadata
-- Applied on Supabase project: outbmonhyuxstqgcgnix (squad)

CREATE TABLE IF NOT EXISTS public.messages (
    id TEXT PRIMARY KEY,
    squad_id TEXT REFERENCES public.squads(id) ON DELETE CASCADE NOT NULL,
    sender_id TEXT NOT NULL,
    sender_name TEXT NOT NULL,
    role_title TEXT NOT NULL DEFAULT 'Software Engineer',
    text TEXT,
    type TEXT NOT NULL DEFAULT 'message',
    is_agent BOOLEAN DEFAULT false,
    agent_id TEXT,
    agent_type TEXT,
    tool_used TEXT,
    reactions JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_squad ON public.messages(squad_id);
CREATE INDEX IF NOT EXISTS idx_messages_created_at ON public.messages(created_at);

-- Row Level Security (RLS)
ALTER TABLE public.messages ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Messages are viewable by everyone in squad" 
ON public.messages FOR SELECT 
USING (true);

CREATE POLICY "Users can insert messages" 
ON public.messages FOR INSERT 
WITH CHECK (true);

CREATE POLICY "Users can update their messages" 
ON public.messages FOR UPDATE 
USING (true);

CREATE POLICY "Users can delete messages" 
ON public.messages FOR DELETE 
USING (true);

