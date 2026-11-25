from fastapi import APIRouter, HTTPException, Query
from typing import Optional, Dict, Any
from sse_starlette.sse import EventSourceResponse
import json

from app.schemas.agent import AgentDeliberationRequest, AgentDeliberationResponse
from app.services.agents.runner_service import runner_service

router = APIRouter(prefix="/squads/{squad_id}/agents", tags=["AI Agents & LangGraph Orchestration"])

@router.post("/deliberate", response_model=AgentDeliberationResponse)
async def deliberate_agents(squad_id: str, req: AgentDeliberationRequest):
    """
    Executes an agent deliberation / task execution cycle.
    Routes to the configured runner (MockRunner or LangGraphRunner).
    """
    runner = runner_service.get_runner()
    result = await runner.invoke(
        squad_id=squad_id,
        user_id=req.user_id,
        prompt=req.prompt,
        agent_id=req.agent_id,
        context=req.context
    )
    return result

@router.get("/stream")
async def stream_agents(
    squad_id: str,
    prompt: str = Query(..., description="User prompt or task trigger"),
    user_id: str = Query(..., description="User ID triggering deliberation"),
    agent_id: Optional[str] = Query(None, description="Optional target specialist agent ID")
):
    """
    Real-time Server-Sent Events (SSE) stream for agent thoughts, tool calls, and LLM tokens.
    Consumed by frontend EventSource or fetch ReadableStream.
    """
    runner = runner_service.get_runner()

    async def event_generator():
        async for item in runner.stream_deliberation(
            squad_id=squad_id,
            user_id=user_id,
            prompt=prompt,
            agent_id=agent_id
        ):
            yield {
                "event": item.get("type", "message"),
                "data": json.dumps(item)
            }

    return EventSourceResponse(event_generator())
