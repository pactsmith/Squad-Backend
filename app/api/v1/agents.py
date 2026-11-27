import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sse_starlette.sse import EventSourceResponse

from app.schemas.agent import AgentDeliberationRequest, AgentDeliberationResponse
from app.security.squad_access import AuthorizedSquadContext, get_authorized_squad_context
from app.services.agents.runner_service import runner_service

router = APIRouter(prefix="/squads/{squad_id}/agents", tags=["AI Agents & LangGraph Orchestration"])


def _resolve_verified_user_id(
    auth_ctx: AuthorizedSquadContext,
    supplied_user_id: Optional[str] = None,
) -> str:
    verified = str(auth_ctx.user_id)
    if supplied_user_id is not None and supplied_user_id.strip() and supplied_user_id.strip() != verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "user_identity_mismatch",
                "message": "Authenticated user does not match supplied user_id.",
            },
        )
    return verified


@router.post("/deliberate", response_model=AgentDeliberationResponse)
async def deliberate_agents(
    squad_id: str,
    req: AgentDeliberationRequest,
    auth_ctx: AuthorizedSquadContext = Depends(get_authorized_squad_context),
):
    """
    Executes an agent deliberation / task execution cycle for an authorized squad member.
    """
    verified_user_id = _resolve_verified_user_id(auth_ctx, req.user_id)
    runner = runner_service.get_runner()
    result = await runner.invoke(
        squad_id=auth_ctx.squad_id,
        user_id=verified_user_id,
        prompt=req.prompt,
        agent_id=req.agent_id,
        context=req.context,
    )
    return result


@router.get("/stream")
async def stream_agents(
    squad_id: str,
    prompt: str = Query(..., description="User prompt or task trigger"),
    user_id: Optional[str] = Query(None, description="Optional legacy user ID; must match verified token"),
    agent_id: Optional[str] = Query(None, description="Optional target specialist agent ID"),
    auth_ctx: AuthorizedSquadContext = Depends(get_authorized_squad_context),
):
    """
    Real-time Server-Sent Events (SSE) stream for an authorized squad member.
    """
    verified_user_id = _resolve_verified_user_id(auth_ctx, user_id)
    runner = runner_service.get_runner()

    async def event_generator():
        async for item in runner.stream_deliberation(
            squad_id=auth_ctx.squad_id,
            user_id=verified_user_id,
            prompt=prompt,
            agent_id=agent_id,
        ):
            yield {
                "event": item.get("type", "message"),
                "data": json.dumps(item),
            }

    return EventSourceResponse(event_generator())
