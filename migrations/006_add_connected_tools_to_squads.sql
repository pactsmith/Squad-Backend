-- Migration 006: Add connected_tools JSONB column to squads table
ALTER TABLE public.squads ADD COLUMN IF NOT EXISTS connected_tools JSONB DEFAULT '[]'::jsonb;

