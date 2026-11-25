# Squad-Backend · 3-Tier Enterprise API & Database Tier

> **Application & Database Tier** of the 3-Tier Enterprise Agentic Architecture.  
> FastAPI REST API services, LangGraph multi-agent orchestration, Universal Model Context Protocol (MCP) gateway, and Supabase PostgreSQL 17.

---

## 📌 Architectural Overview

Squad-Backend provides the secure API boundary, credential management, autonomous agent runtime, and database storage for the **Squad** collaboration workspace.

```text
Squad-Backend/
├── app/
│   ├── main.py                                      # FastAPI application entrypoint & middleware
│   ├── config.py                                    # Pydantic environment settings
│   ├── api/v1/                                      # API v1 REST endpoints
│   │   ├── auth.py                                  # User profiles & username search
│   │   ├── squads.py                                # Squads, rosters, and memberships
│   │   ├── messages.py                              # Realtime messages, delivery & read receipts
│   │   ├── integrations.py                          # MCP Marketplace & Connection manager
│   │   ├── agents.py                                # Autonomous AI agent deliberation & SSE
│   │   └── storage.py                               # Avatar and asset upload proxy
│   ├── db/
│   │   ├── session.py                               # Supabase PostgreSQL client singleton
│   │   └── repositories/                            # Repository layer
│   │       ├── auth_repo.py                         # Profile queries
│   │       ├── squad_repo.py                        # Squad queries
│   │       ├── message_repo.py                      # Message stream & delivery updates
│   │       └── mcp_repo.py                          # Encrypted MCP connections & tool cache
│   ├── schemas/                                     # Pydantic request/response models
│   └── services/
│       └── mcp/                                     # Model Context Protocol engine
│           ├── client.py                            # Universal MCP client & live API executor
│           └── security.py                          # AES-GCM / Fernet encryption at rest
├── migrations/                                      # Versioned PostgreSQL DDL & RLS migrations (001-011)
├── tests/                                           # Pytest suite (15 unit & integration tests)
├── requirements.txt                                 # Python dependencies
├── .env.example                                     # Environment variable template
└── README.md
```

---

## ⚡ REST API Endpoints (`/api/v1`)

### 1. Health & Diagnostics
* `GET /health` and `GET /api/v1/health`: System status, agent engine, and database connection.

### 2. Universal MCP & Tool Gateway
* `GET /api/v1/integrations/marketplace?user_id={id}`: Full tool catalog with real-time user connection status.
* `GET /api/v1/integrations/connections?user_id={id}`: List connected tools for user (secrets sanitized).
* `POST /api/v1/integrations/connect`: Connect an external tool (GitHub, Slack, etc.) or custom MCP server with token validation.
* `POST /api/v1/integrations/{id}/disconnect`: Disconnect and revoke an integration.
* `POST /api/v1/integrations/{id}/sync-tools`: Refresh tool discovery via `tools/list`.
* `GET /api/v1/integrations/logs?user_id={id}`: Audit execution history.
* `POST /api/v1/mcp/execute`: Autonomous or user tool execution (`tools/call`).
* `POST /api/v1/mcp/confirm-action`: Human-in-the-loop approval confirmation.
* `POST /api/v1/mcp/ping`: Remote MCP server reachability and latency ping.

### 3. Messages & Delivery Tracking
* `GET /api/v1/messages?squad_id={id}`: Fetch message history for a squad.
* `POST /api/v1/messages`: Post a message.
* `PATCH /api/v1/messages/{id}`: Update, pin, or star a message.
* `DELETE /api/v1/messages/{id}`: Delete message ("for me" or "for everyone").
* `POST /api/v1/messages/delivered`: Mark messages as delivered (double gray ticks ✓✓).
* `POST /api/v1/messages/read`: Mark messages as read (double blue ticks ✓✓).

### 4. Squads & Profiles
* `GET /api/v1/squads?user_id={id}`: Fetch squads and direct chats for a user.
* `POST /api/v1/squads`: Create a new squad or 1-on-1 direct conversation.
* `GET /api/v1/auth/profile/{identifier}`: Fetch user profile by ID, username, or email.
* `GET /api/v1/auth/profiles/search?q={query}`: Search teammates.

### 5. Multi-Agent Deliberation
* `POST /api/v1/squads/{id}/agents/deliberate`: Run multi-agent routing with MCP tools.
* `GET /api/v1/squads/{id}/agents/stream`: Server-Sent Events (SSE) token stream.

---

## 🔒 Security & Credential Isolation

* **AES-GCM / Fernet Encryption**: All user API keys, Personal Access Tokens (PATs), and OAuth secrets are encrypted before persisting to the database.
* **Zero Secrets in Frontend**: `sanitize_connection` strips all credential fields from API responses.
* **Live Provider Token Validation**: GitHub tokens are verified with `https://api.github.com/user` upon connection. Invalid or expired tokens are rejected with descriptive HTTP 400 errors.

---

## 🚀 Running the Backend

```bash
# Activate virtual environment
cd Squad-Backend
.\.venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Run server with hot reload
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

---

## 🧪 Running Backend Pytest Suite

```bash
# Run all 15 tests with verbose output
python -m pytest tests -v
```
