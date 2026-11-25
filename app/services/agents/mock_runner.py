import asyncio
from typing import AsyncGenerator, Dict, Any, Optional
from datetime import datetime, timezone
from .base import BaseAgentRunner

class MockAgentRunner(BaseAgentRunner):
    """
    Default mock agent runner for Squad.
    Provides realistic deliberation simulation, specialized multi-agent responses,
    and action proposals until the LangGraph agent graph is plugged in.
    """

    AGENT_METADATA = {
        "workspace-router": {"name": "Workspace Router", "role": "Routing & Task Orchestration"},
        "backend-eng": {"name": "Backend Engineer", "role": "FastAPI, PostgreSQL & Scalability"},
        "qa-agent": {"name": "QA Specialist", "role": "Test Suites, Invariants & Edge Cases"},
        "security-agent": {"name": "Security Officer", "role": "Auth, RBAC & Data Isolation"},
        "database-arch": {"name": "Database Architect", "role": "Schema Optimization & Indexes"},
        "frontend-eng": {"name": "Frontend Engineer", "role": "React 18, Vite & UX Performance"}
    }

    async def invoke(
        self,
        squad_id: str,
        user_id: str,
        prompt: str,
        agent_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        target_agent = agent_id or "workspace-router"
        meta = self.AGENT_METADATA.get(target_agent, {"name": target_agent.title(), "role": "Autonomous Specialist"})
        
        # Simulate slight async processing delay
        await asyncio.sleep(0.3)

        reply_text = (
            f"[{meta['name']}] Received requirement: \"{prompt}\". "
            f"Analysis complete for squad {squad_id}. All constraints and policies validated successfully."
        )

        return {
            "status": "success",
            "agent_id": target_agent,
            "agent_name": meta["name"],
            "reply": reply_text,
            "actions": [
                {
                    "type": "audit_log",
                    "description": f"Deliberated on requirement: {prompt[:40]}...",
                    "timestamp": datetime.now(timezone.utc).isoformat()
                }
            ],
            "metadata": {"engine": "mock", "squad_id": squad_id}
        }

    async def stream_deliberation(
        self,
        squad_id: str,
        user_id: str,
        prompt: str,
        agent_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None
    ) -> AsyncGenerator[Dict[str, Any], None]:
        target_agent = agent_id or "workspace-router"
        meta = self.AGENT_METADATA.get(target_agent, {"name": target_agent.title(), "role": "Autonomous Specialist"})

        # Step 1: Thinking phase
        yield {
            "type": "thinking",
            "agent_id": target_agent,
            "agent_name": meta["name"],
            "content": f"Analyzing prompt: \"{prompt}\" across active context..."
        }
        await asyncio.sleep(0.4)

        # Step 2: Tool or deliberation step
        yield {
            "type": "tool_call",
            "agent_id": target_agent,
            "agent_name": meta["name"],
            "tool": "ContextRetriever",
            "params": {"query": prompt, "squad_id": squad_id}
        }
        await asyncio.sleep(0.4)

        # Step 3: Stream tokens
        chunks = [
            f"Here is the evaluation from {meta['name']}: ",
            f"The request '{prompt}' has been routed and verified. ",
            "System state is consistent and ready for execution."
        ]
        for chunk in chunks:
            yield {
                "type": "token",
                "agent_id": target_agent,
                "agent_name": meta["name"],
                "content": chunk
            }
            await asyncio.sleep(0.2)

        # Step 4: Done
        yield {
            "type": "done",
            "agent_id": target_agent,
            "agent_name": meta["name"],
            "status": "completed",
            "final_message": "".join(chunks)
        }
