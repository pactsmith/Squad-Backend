-- Migration 005: Add cleared_at to squad_members for per-user chat clearing isolation
ALTER TABLE public.squad_members ADD COLUMN IF NOT EXISTS cleared_at TIMESTAMPTZ DEFAULT NULL;

