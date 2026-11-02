# Squad-Backend · Synapse AI Orchestration Services

> **Server-Side Architecture, PostgreSQL Schema, Real-Time Gateway & AI Router Engine**  
> Companion repository to [`Squad`](../Squad) (Frontend React 18 SPA).

---

## 📌 Architectural Blueprint

Squad-Backend implements the architecture specified in `Squad_Backend_Architecture_Step_by_Step_Plan.pdf`:

```text
Squad-Backend/
├── migrations/                      # Versioned PostgreSQL DDL & RLS migrations
│   └── 001_init_auth_and_rbac.sql   # Profiles, Squads, and Squad Memberships
├── src/                             # Future API, Realtime WebSockets & AI Router
└── README.md
```

---

## 🗄️ Database & Cloud Infrastructure (Supabase)

* **Supabase Project Name:** `squad`
* **Project Reference:** `outbmonhyuxstqgcgnix`
* **Database Engine:** PostgreSQL 17.11 (Managed Supabase)
* **Region:** Europe (eu-west-1)
* **Row-Level Security (RLS):** Fully enabled on all core tables (`profiles`, `squads`, `squad_members`) with strict RBAC rules.

---

## 🛡️ Role-Based Access Control (RBAC) Hierarchy

The backend enforces a three-tier access model within group squads:
* 👑 **Owner**: Full control, danger zone actions, exclusive ownership transfer, and squad dissolution.
* 🛡️ **Admin**: Member management, permanent AI agent pool configuration, task approvals (HITL sign-offs), and broadcast mode toggles.
* 👤 **Member**: Standard conversation participation, emoji reactions, and agent invocation (subject to squad governance policies).

