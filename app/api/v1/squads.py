from fastapi import APIRouter, HTTPException, Query
from typing import Optional, List, Dict, Any
from app.db.repositories.squads_repo import squads_repo
from app.schemas.squad import (
    SquadCreate,
    SquadUpdate,
    AddMemberRequest,
    UpdateMemberRoleRequest,
    SquadMemberStateUpdate,
    UpdateToolsRequest
)

router = APIRouter(prefix="/squads", tags=["Squads & Workspaces"])

@router.get("")
async def list_squads(user_id: str = Query(..., description="Current user ID")):
    """List all squads the user is a member of, with membership roles."""
    squads = squads_repo.list_for_user(user_id)
    return {"data": squads}

@router.get("/{squad_id}")
async def get_squad(squad_id: str):
    """Get single squad metadata by ID."""
    squad = squads_repo.get_by_id(squad_id)
    if not squad:
        raise HTTPException(status_code=404, detail="Squad not found")
    return {"data": squad}

@router.post("")
async def create_squad(req: SquadCreate, creator_id: Optional[str] = Query(None, description="Creator user ID")):
    """Create a new squad workspace or direct conversation."""
    new_squad = squads_repo.create(req.model_dump(), creator_id=creator_id or req.owner_id)
    return {"data": new_squad}

@router.patch("/{squad_id}")
async def update_squad(squad_id: str, req: SquadUpdate):
    """Update squad name, description, avatar emoji, or tools."""
    updated = squads_repo.update(squad_id, req.model_dump(exclude_unset=True))
    if not updated:
        raise HTTPException(status_code=404, detail="Squad not found or update failed")
    return {"data": updated}

@router.delete("/{squad_id}")
async def delete_squad(squad_id: str):
    """Delete a squad permanently."""
    squads_repo.delete(squad_id)
    return {"status": "success"}

@router.get("/{squad_id}/members")
async def get_squad_members(squad_id: str):
    """Get all members of a squad with their profile metadata."""
    members = squads_repo.get_members(squad_id)
    return {"data": members}

@router.post("/{squad_id}/members")
async def add_squad_member(squad_id: str, req: AddMemberRequest):
    """Add a member to a squad."""
    member = squads_repo.add_member(squad_id, req.user_id, req.role)
    return {"data": member}

@router.delete("/{squad_id}/members/{user_id}")
async def remove_squad_member(squad_id: str, user_id: str):
    """Remove a member from a squad."""
    squads_repo.remove_member(squad_id, user_id)
    return {"status": "success"}

@router.patch("/{squad_id}/members/{user_id}")
async def update_squad_member_role(squad_id: str, user_id: str, req: UpdateMemberRoleRequest):
    """Update a member's role (owner, admin, member)."""
    res = squads_repo.update_member_role(squad_id, user_id, req.role)
    return {"data": res}

@router.patch("/{squad_id}/members/{user_id}/state")
async def update_member_chat_state(squad_id: str, user_id: str, req: SquadMemberStateUpdate):
    """Update a member's private chat state (pinned, archived, muted, favourite, unread, cleared_at)."""
    res = squads_repo.update_member_chat_state(squad_id, user_id, req.model_dump(exclude_unset=True))
    return {"data": res}

@router.put("/{squad_id}/tools")
async def update_squad_tools(squad_id: str, req: UpdateToolsRequest):
    """Update connected MCP tools for a squad."""
    updated = squads_repo.update_connected_tools(squad_id, req.tools)
    return {"data": updated}
