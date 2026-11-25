# Assumptions & Open Decisions — SquadChat Agent Service

Every assumption made during implementation is recorded here for review.

## Step 1: Scaffold & Contracts (Approved at Checkpoint 1)

1. **Root Folder Location**: All `agent-service` files live at `D:\SquadChat\Squad-Backend\Agent_WorkFlow\` inside `Squad-Backend` on branch `feat/agent-service`.
2. **Naming Alignment**: All references to the old name "Synapse" are normalized to **SquadChat**.
3. **Stdlib `logging` Collision Prevention**: `logging/shadow_log.py` will be placed inside `logging/` **without** `logging/__init__.py` so Python's stdlib `logging` module is never shadowed.
4. **Urgency Field Type in `decision_output.json`**: `urgency` uses constrained string enum `"low" | "medium" | "high" | "critical"`.
5. **Strict Contract Invariants**:
   - `settings.max_agent_depth` is capped at `1` (`0..1`).
   - `message.created_at` and top-level `timestamp` require RFC 3339 / ISO 8601 `date-time` with timezone (`Z` or offset), checked in `contracts/validator.py` via stdlib `datetime.fromisoformat`.
   - `validate_decision_output` enforces `silenced=True => replies == []`.
6. **TechLead Agent Identity (Confirmed by User)**:
   - Use `"tech-lead"` with display name `"Tech Lead"` (user will add it to frontend `agentRegistry.js`).
   - Existing IDs from `D:\SquadChat\src\data\agentRegistry.js`: `"qa-agent"` (`"QA Agent"`) and `"product-mgr"` (`"Product Manager"`).
7. **Live Schema & Idempotency (Confirmed by User)**:
   - Do **not** add `client_message_id` or `depth` columns to live `public.messages`.
   - Derive idempotency deterministically from `messages.id` (e.g., `agent-<agent_id>-<trigger_message_id>`), and put any genuinely needed schema changes in `proposed_migrations/` for review.
