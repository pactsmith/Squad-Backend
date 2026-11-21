# Squad-Backend · Synapse AI Orchestration Services

> **Server-Side Architecture, PostgreSQL Schema, Real-Time Gateway & Cloud Infrastructure**  
> Companion repository to [`Squad`](../Squad) (Frontend React 18 + Vite SPA).

---

## 📌 Architectural Overview

Squad-Backend provides the database schema, real-time WebSocket communication layer, security policies, and asset storage for the **SquadChat (Synapse)** collaboration workspace.

All backend services are deployed and managed on **Supabase (PostgreSQL 17)** with strict Row-Level Security (RLS) policies enforcing multi-tenant isolation, Role-Based Access Control (RBAC), and cross-device synchronization.

```text
Squad-Backend/
├── migrations/                                      # Versioned PostgreSQL DDL & RLS migrations
│   ├── 001_init_auth_and_rbac.sql                   # Profiles, Squads, and Squad Memberships
│   ├── 002_create_messages_table.sql                # Messages table with sender types & attachments
│   ├── 003_add_username_to_profiles.sql             # Unique @username column & index on profiles
│   ├── 004_enable_realtime_for_messages.sql         # Supabase Realtime publication on messages
│   ├── 005_add_cleared_at_to_squad_members.sql      # Per-member cleared_at timestamp for chat clear
│   ├── 006_add_connected_tools_to_squads.sql       # JSONB connected_tools column on squads
│   ├── 007_enable_cross_device_realtime_and_preferences.sql # Cross-device sync & profile preferences
│   ├── 008_add_avatar_url_bio_and_storage_bucket.sql# Avatars storage bucket & RLS policies
│   ├── 009_add_whatsapp_features_and_rpc_functions.sql # WhatsApp metadata & RPC read/deliver/delete functions
│   ├── 010_add_last_seen_to_profiles.sql            # Online presence & last_seen_at tracking
│   └── 011_add_pagination_indexes_and_read_watermarks.sql # Cursor pagination indexes & O(1) read watermarks
└── README.md
```

---

## 🗄️ Database & Cloud Infrastructure (Supabase)

* **Supabase Project Name:** `squad`
* **Project Reference ID:** `outbmonhyuxstqgcgnix`
* **Database Engine:** PostgreSQL 17.11 (Managed Supabase)
* **Region:** Europe (eu-west-1)
* **Row-Level Security (RLS):** Enabled across all application tables (`profiles`, `squads`, `squad_members`, `messages`, `storage.objects`).
* **Realtime Replication:** `REPLICA IDENTITY FULL` enabled on `messages`, `profiles`, `squads`, and `squad_members` published to `supabase_realtime`.
* **Object Storage:** Public bucket `avatars` with RLS access policies for user profile pictures and custom squad avatars.

---

## 📜 Migrations Ledger

| Migration File | Description | Impacted Entities |
| :--- | :--- | :--- |
| `001_init_auth_and_rbac.sql` | Base profiles, squads, squad memberships, and initial RLS policies. | `public.profiles`, `public.squads`, `public.squad_members` |
| `002_create_messages_table.sql` | Core messages table supporting human & AI agent senders, attachments, reactions, and RLS. | `public.messages` |
| `003_add_username_to_profiles.sql` | Unique `@username` identifier with B-tree index for profile lookup and mentions. | `public.profiles(username)` |
| `004_enable_realtime_for_messages.sql` | Adds `public.messages` to the `supabase_realtime` publication with `REPLICA IDENTITY FULL`. | `supabase_realtime` |
| `005_add_cleared_at_to_squad_members.sql` | Adds `cleared_at TIMESTAMPTZ` per member to allow per-user chat clearing without affecting peers. | `public.squad_members(cleared_at)` |
| `006_add_connected_tools_to_squads.sql` | Adds `connected_tools JSONB` to persist squad-level Model Context Protocol (MCP) gateways. | `public.squads(connected_tools)` |
| `007_enable_cross_device_realtime_and_preferences.sql` | Adds `preferences JSONB` to profiles and adds `squad_members`, `squads`, and `profiles` to Realtime. | `public.profiles(preferences)`, `supabase_realtime` |
| `008_add_avatar_url_bio_and_storage_bucket.sql` | Adds `avatar_url` & `bio` columns, creates the `avatars` storage bucket, and configures storage policies. | `public.profiles`, `storage.buckets`, `storage.objects` |
| `009_add_whatsapp_features_and_rpc_functions.sql` | Adds WhatsApp message columns (`reply_to`, `is_pinned`, `is_starred`, `forwarded`, `deleted_for`, `read_by`, `delivered_to`) and 4 RPC functions (`delete_message_for_user`, `delete_multiple_messages_for_user`, `mark_messages_as_delivered`, `mark_messages_as_read`). | `public.messages`, public functions |
| `010_add_last_seen_to_profiles.sql` | Adds `last_seen_at TIMESTAMPTZ` and presence indexes to `profiles` for real-time online/offline and last-seen status tracking. | `public.profiles(last_seen_at, is_online)` |
| `011_add_pagination_indexes_and_read_watermarks.sql` | Adds composite pagination indexes on `messages(squad_id, created_at DESC)`, watermark columns on `squad_members`, and atomic `mark_squad_as_read` RPC function. | `public.messages`, `public.squad_members`, public functions |

---

## 🗃️ Core Schema Reference

### 1. `public.profiles`
Stores user profile information linked to Supabase Auth (`auth.users.id`).
```sql
CREATE TABLE public.profiles (
    id UUID PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    email TEXT UNIQUE NOT NULL,
    username TEXT UNIQUE,
    full_name TEXT,
    avatar_url TEXT,
    bio TEXT,
    role TEXT DEFAULT 'engineer',
    is_online BOOLEAN DEFAULT false,
    last_seen_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()),
    preferences JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL
);
```

### 2. `public.squads`
Stores persistent group squads and 1-on-1 direct conversations.
```sql
CREATE TABLE public.squads (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name TEXT NOT NULL,
    description TEXT,
    avatar_emoji TEXT DEFAULT '🚀',
    owner_id UUID REFERENCES auth.users(id) ON DELETE SET NULL,
    type TEXT DEFAULT 'group' CHECK (type IN ('group', 'direct')),
    connected_tools JSONB DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL
);
```

### 3. `public.squad_members`
Junction table tracking membership, governance roles, and per-user clear timestamps.
```sql
CREATE TABLE public.squad_members (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    squad_id UUID NOT NULL REFERENCES public.squads(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('owner', 'admin', 'member')),
    cleared_at TIMESTAMPTZ DEFAULT NULL,
    joined_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL,
    UNIQUE(squad_id, user_id)
);
```

### 4. `public.messages`
Unified message stream supporting human users and AI agents.
```sql
CREATE TABLE public.messages (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    squad_id UUID NOT NULL REFERENCES public.squads(id) ON DELETE CASCADE,
    sender_id UUID REFERENCES auth.users(id) ON DELETE SET NULL,
    sender_name TEXT NOT NULL,
    sender_type TEXT NOT NULL DEFAULT 'human' CHECK (sender_type IN ('human', 'agent', 'system')),
    content TEXT NOT NULL,
    attachments JSONB DEFAULT '[]'::jsonb,
    reactions JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT timezone('utc'::text, now()) NOT NULL
);
```

---

## 🛡️ Role-Based Access Control (RBAC) & Policies

The backend enforces strict database-level security through PostgreSQL Row-Level Security:
* 👑 **Owner**:
  - Update squad metadata, name, description, avatar emoji, and connected MCP tools.
  - Transfer ownership or permanently dissolve/delete squads.
  - Delete messages across the entire squad ("Delete for everyone").
* 🛡️ **Admin**:
  - Invite new members and manage AI agent pool configurations.
  - Modify squad governance policies and broadcast mode toggles.
  - Approve or decline agent action proposals (HITL sign-offs).
* 👤 **Member**:
  - Read messages and view squad members.
  - Post messages, send attachments, and submit single emoji reactions.
  - Clear individual message history ("Clear Chat" using `cleared_at`).
  - Perform "Delete for me" without impacting peers.

---

## ⚡ Supabase Realtime & Cross-Device Sync

Supabase Realtime WebSocket engine broadcasts events across all active client instances:
1. **Message Stream**: Realtime `INSERT`, `UPDATE`, and `DELETE` on `public.messages` ensuring instant message arrival and status ticks.
2. **Squad & Member Changes**: Realtime `INSERT`/`UPDATE`/`DELETE` on `public.squads` and `public.squad_members` ensures roster updates and tool configurations propagate instantly.
3. **Preferences & Profile**: Realtime profile updates synchronize user preferences (e.g. pinned chats, muted chats, theme settings) across linked devices seamlessly.
4. **Presence**: Ephemeral online/offline state and typing indicators transmitted via Supabase Realtime Presence channels.

---

## 📦 Object Storage (`avatars`)

User profile pictures and squad avatars are stored in the Supabase Storage bucket `avatars`:
* **Public URL format:** `https://outbmonhyuxstqgcgnix.supabase.co/storage/v1/object/public/avatars/<filename>`
* **Storage RLS Policies:**
  - `Public Avatar Read Policy`: Anyone can view uploaded avatars.
  - `Public Avatar Upload Policy`: Authenticated users can upload avatar files.
  - `Public Avatar Update Policy`: Authenticated users can update their avatar files.
  - `Public Avatar Delete Policy`: Authenticated users can delete their avatar files.
