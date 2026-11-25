# 🤖 Squad-Backend: LangGraph Developer Guide

> **Welcome!** This guide is specifically prepared for the AI / LangGraph Engineer building the multi-agent orchestration for **Squad (Synapse)**.
>
> The backend server (FastAPI) and frontend (React SPA) are already fully configured with 3-Tier Enterprise Architecture. All API contracts, WebSocket/SSE event pipelines, and routing hooks are in place. **You can plug in your LangGraph workflow without touching any frontend code or modifying the core database tables.**

---

## 📂 Architecture & Key Files

The agent runner subsystem is located at:
```text
Squad-Backend/app/services/agents/
├── base.py                 # Abstract protocol (BaseAgentRunner) defining invoke() and stream_deliberation()
├── runner_service.py       # Central factory switching between mock and langgraph
├── mock_runner.py          # Fallback simulation runner
└── langgraph_adapter.py    # ◄── YOUR CODE GOES HERE
```

---

## 🚀 How to Implement Your LangGraph Agent

### Step 1: Install LangGraph
Inside `Squad-Backend`:
```powershell
.\.venv\Scripts\pip.exe install langgraph langchain-core langchain-openai
```

### Step 2: Write Your Workflow in `app/services/agents/langgraph_adapter.py`
In `langgraph_adapter.py`, you will find `LangGraphAgentRunner`. Connect your `StateGraph`:

```python
from langgraph.graph import StateGraph, END
from langgraph.checkpoint.memory import MemorySaver
from .base import BaseAgentRunner

# 1. Define your Agent State
class SquadState(TypedDict):
    squad_id: str
    user_id: str
    messages: list
    active_agent: str

# 2. Define Node Functions (Router, Backend Eng, Security, etc.)
def router_node(state: SquadState):
    # Determine which specialist handles the user prompt
    return {"active_agent": "backend-eng"}

def specialist_node(state: SquadState):
    # Call your LLM (OpenAI / Anthropic / Gemini)
    response = call_llm(state["messages"])
    return {"messages": state["messages"] + [response]}

# 3. Compile Graph in LangGraphAgentRunner.__init__
class LangGraphAgentRunner(BaseAgentRunner):
    def __init__(self):
        workflow = StateGraph(SquadState)
        workflow.add_node("router", router_node)
        workflow.add_node("specialist", specialist_node)
        workflow.set_entry_point("router")
        workflow.add_edge("router", "specialist")
        workflow.add_edge("specialist", END)
        self.app = workflow.compile(checkpointer=MemorySaver())

    # 4. Implement invoke() for batch deliberation
    async def invoke(self, squad_id, user_id, prompt, agent_id=None, context=None):
        inputs = {"squad_id": squad_id, "user_id": user_id, "messages": [{"role": "user", "content": prompt}]}
        result = await self.app.ainvoke(inputs)
        return {
            "status": "success",
            "agent_id": result.get("active_agent", "backend-eng"),
            "agent_name": "AI Specialist",
            "reply": result["messages"][-1]["content"]
        }

    # 5. Implement stream_deliberation() for live SSE streaming
    async def stream_deliberation(self, squad_id, user_id, prompt, agent_id=None, context=None):
        inputs = {"squad_id": squad_id, "user_id": user_id, "messages": [{"role": "user", "content": prompt}]}
        async for event in self.app.astream_events(inputs, version="v2"):
            if event["event"] == "on_chat_model_stream":
                token = event["data"]["chunk"].content
                yield {"type": "token", "content": token}
            elif event["event"] == "on_tool_start":
                yield {"type": "tool_call", "tool": event["name"], "params": event["data"]}
```

---

## ⚡ Activating LangGraph in the Backend

In `Squad-Backend/.env`, simply set:
```env
AGENT_ENGINE=langgraph
```
Restart the backend (`py run.py`). All frontend requests to:
- `POST /api/v1/squads/{id}/agents/deliberate`
- `GET /api/v1/squads/{id}/agents/stream`

will automatically execute your LangGraph graph and stream responses in real-time!

---

## 🛡️ Built-in MCP Tools Integration
The frontend passes squad-level MCP tool configurations in `context["tools"]`. You can convert these directly to LangChain / LangGraph `@tool` decorators.
