# Assumptions & Open Decisions — SquadChat Agent Service

Every assumption made during implementation is recorded here for review.

## Step 1: Scaffold & Contracts

1. **Root Folder Location**: All `agent-service` files are placed directly at `D:\SquadChat\Squad-Backend\Agent_WorkFlow\` ("contents at the folder root"), inside the `Squad-Backend` repository on branch `feat/agent-service`.
2. **Naming Alignment**: All references to the old name "Synapse" are normalized to **SquadChat**.
3. **Stdlib `logging` Collision Prevention**: Python's standard library includes a top-level `logging` module. Keeping `logging/shadow_log.py` **without** `logging/__init__.py` prevents `Agent_WorkFlow/logging` from shadowing Python's stdlib `logging` module; callers load `logging/shadow_log.py` via a helper or `importlib` so third-party libraries (`httpx`, `pytest`, etc.) remain unaffected.
4. **Urgency Field Type in `decision_output.json`**: Represented `urgency` as a constrained string enum (`"low" | "medium" | "high" | "critical"`) instead of an unbounded float, making thresholds and shadow logs unambiguous. (If a `0.0-1.0` float is preferred, this schema can be adjusted at Checkpoint 1.)
5. **Replies vs. Silence (`none`)**: In `decision_output.json`, `decisions[].mode` allows `"none" | "react" | "suggest" | "reply" | "interrupt"`, whereas `replies[].mode` forbids `"none"` because silent decisions must emit no chat reply.
6. **Agent Depth Tracking (`message.depth`)**: Added optional `depth` (integer `>= 0`) on input `message` objects so the orchestrator can deterministically enforce `max_agent_depth` (0 or 1) without guessing from text.

## Open Decisions Requiring User Confirmation (Before Step 6)

- **TechLead Agent ID in Frontend Registry**: Inspected `D:\SquadChat\src\data\agentRegistry.js`. Found exact IDs for:
  - `qa-agent` (**QA Agent**)
  - `product-mgr` (**Product Manager**)
  - There is **no** `tech-lead` or `techlead` entry in `agentRegistry.js`; the closest engineering IDs are `backend-eng` (**Backend Engineer**), `frontend-eng` (**Frontend Engineer**), `devops-agent` (**DevOps Agent**), and `workspace-router` (**Workspace Router**).
  - **Question**: Should TechLead map to `backend-eng` (existing ID in `agentRegistry.js`), or should a new `tech-lead` ID be added to both `agent-service` and `agentRegistry.js`?
