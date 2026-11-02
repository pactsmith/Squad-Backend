-- Migration 003: Add unique username column to profiles table
ALTER TABLE profiles ADD COLUMN IF NOT EXISTS username text UNIQUE;

-- Populate existing profiles with unique usernames
UPDATE profiles SET username = 'sachin' WHERE email = 'sachin@synapse.ai' AND username IS NULL;
UPDATE profiles SET username = 'aman' WHERE email = 'aman@synapse.ai' AND username IS NULL;
UPDATE profiles SET username = 'rahul' WHERE email = 'rahul@synapse.ai' AND username IS NULL;
UPDATE profiles SET username = 'priya' WHERE email = 'priya@synapse.ai' AND username IS NULL;
UPDATE profiles SET username = 'neha' WHERE email = 'neha@synapse.ai' AND username IS NULL;
UPDATE profiles SET username = 'raghav' WHERE email = 'raghavpatidar9986@gmail.com' AND username IS NULL;

-- Fallback for any unassigned profiles
UPDATE profiles SET username = split_part(email, '@', 1) WHERE username IS NULL;

-- Index for instant username searches
CREATE INDEX IF NOT EXISTS idx_profiles_username ON profiles (username);

