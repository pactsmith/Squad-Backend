from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.db.repositories.profiles_repo import ProfilesRepository, profiles_repo
from app.db.repositories.squads_repo import SquadsRepository, squads_repo
from app.schemas.squad import (
    AddMemberRequest,
    DirectChatRequest,
    SquadCreate,
    SquadMemberStateUpdate,
    SquadUpdate,
    UpdateMemberRoleRequest,
    UpdateToolsRequest,
)
from app.security.auth import AuthenticatedPrincipal, get_authenticated_principal
from app.security.squad_access import AuthorizedSquadContext, get_authorized_squad_context

router = APIRouter(prefix="/squads", tags=["Squads & Workspaces"])


def get_squads_repository() -> SquadsRepository:
    return squads_repo


def get_profiles_repository() -> ProfilesRepository:
    return profiles_repo


def _resolve_verified_user_id(
    principal: AuthenticatedPrincipal,
    supplied_user_id: Optional[str] = None,
) -> str:
    verified = str(principal.user_id)
    if supplied_user_id is not None and supplied_user_id.strip() and supplied_user_id.strip() != verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "user_identity_mismatch",
                "message": "Authenticated user does not match supplied user_id.",
            },
        )
    return verified


def _require_admin_or_owner(auth_ctx: AuthorizedSquadContext) -> None:
    if auth_ctx.role not in {"owner", "admin"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "squad_admin_required",
                "message": "Squad owner or admin role is required.",
            },
        )


def _require_owner(auth_ctx: AuthorizedSquadContext) -> None:
    if auth_ctx.role != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "squad_owner_required",
                "message": "Squad owner role is required.",
            },
        )


@router.get("")
async def list_squads(
    user_id: Optional[str] = Query(default=None, description="Optional legacy user ID; must match verified token"),
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    repo: SquadsRepository = Depends(get_squads_repository),
):
    """List all squads the authenticated user is a member of."""
    verified_user_id = _resolve_verified_user_id(principal, user_id)
    squads = repo.list_for_user(verified_user_id)
    return {"data": squads}


@router.post("/direct")
async def get_or_create_direct_chat(
    req: DirectChatRequest,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    repo: SquadsRepository = Depends(get_squads_repository),
    profiles: ProfilesRepository = Depends(get_profiles_repository),
):
    """
    Server-side authenticated direct-chat creation/resolution.
    Derives initiating user from verified token, validates target participant,
    and enforces exactly two participants idempotently.
    """
    initiating_user_id = str(principal.user_id)
    target_user_id = req.target_user_id.strip()
    if not target_user_id or target_user_id == initiating_user_id:
        raise HTTPException(status_code=400, detail="Valid target_user_id distinct from caller is required")

    target_profile = profiles.get_by_id(target_user_id)
    if not target_profile:
        raise HTTPException(status_code=404, detail="Target user not found")

    target_title = target_profile.get("full_name") or target_profile.get("username") or "Direct Chat"
    direct_chat = repo.get_or_create_direct_chat(
        initiating_user_id=initiating_user_id,
        target_user_id=target_user_id,
        target_title=target_title,
    )
    return {"data": direct_chat}


@router.get("/{squad_id}")
async def get_squad(
    squad_id: str,
    auth_ctx: AuthorizedSquadContext = Depends(get_authorized_squad_context),
    repo: SquadsRepository = Depends(get_squads_repository),
):
    """Get single squad metadata by ID for an authorized member."""
    squad = repo.get_by_id(auth_ctx.squad_id)
    if not squad:
        raise HTTPException(status_code=404, detail="Squad not found")
    return {"data": squad}


@router.post("")
async def create_squad(
    req: SquadCreate,
    creator_id: Optional[str] = Query(None, description="Optional legacy creator ID; must match verified token"),
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    repo: SquadsRepository = Depends(get_squads_repository),
):
    """Create a new squad workspace or direct conversation owned by the authenticated user."""
    _resolve_verified_user_id(principal, creator_id)
    _resolve_verified_user_id(principal, req.owner_id)
    verified_user_id = str(principal.user_id)

    payload = req.model_dump()
    payload["owner_id"] = verified_user_id
    new_squad = repo.create(payload, creator_id=verified_user_id)
    return {"data": new_squad}


@router.patch("/{squad_id}")
async def update_squad(
    squad_id: str,
    req: SquadUpdate,
    auth_ctx: AuthorizedSquadContext = Depends(get_authorized_squad_context),
    repo: SquadsRepository = Depends(get_squads_repository),
):
    """Update squad name, description, avatar emoji, or tools (admin/owner only)."""
    _require_admin_or_owner(auth_ctx)
    updated = repo.update(auth_ctx.squad_id, req.model_dump(exclude_unset=True))
    if not updated:
        raise HTTPException(status_code=404, detail="Squad not found or update failed")
    return {"data": updated}


@router.delete("/{squad_id}")
async def delete_squad(
    squad_id: str,
    auth_ctx: AuthorizedSquadContext = Depends(get_authorized_squad_context),
    repo: SquadsRepository = Depends(get_squads_repository),
):
    """Delete a squad permanently (owner only)."""
    _require_owner(auth_ctx)
    repo.delete(auth_ctx.squad_id)
    return {"status": "success"}


@router.get("/{squad_id}/members")
async def get_squad_members(
    squad_id: str,
    auth_ctx: AuthorizedSquadContext = Depends(get_authorized_squad_context),
    repo: SquadsRepository = Depends(get_squads_repository),
):
    """Get all members of an authorized squad."""
    members = repo.get_members(auth_ctx.squad_id)
    return {"data": members}


@router.post("/{squad_id}/members")
async def add_squad_member(
    squad_id: str,
    req: AddMemberRequest,
    auth_ctx: AuthorizedSquadContext = Depends(get_authorized_squad_context),
    repo: SquadsRepository = Depends(get_squads_repository),
):
    """Add a member to a group squad (admin/owner only; direct chats cannot add 3rd parties)."""
    _require_admin_or_owner(auth_ctx)
    squad = repo.get_by_id(auth_ctx.squad_id)
    if squad and squad.get("type") == "direct":
        raise HTTPException(status_code=403, detail="Cannot add third-party members to a direct conversation")
    member = repo.add_member(auth_ctx.squad_id, req.user_id, req.role)
    return {"data": member}


@router.delete("/{squad_id}/members/{user_id}")
async def remove_squad_member(
    squad_id: str,
    user_id: str,
    auth_ctx: AuthorizedSquadContext = Depends(get_authorized_squad_context),
    repo: SquadsRepository = Depends(get_squads_repository),
):
    """Remove a member from a squad (self-leave or admin/owner)."""
    if user_id != str(auth_ctx.user_id):
        _require_admin_or_owner(auth_ctx)
    repo.remove_member(auth_ctx.squad_id, user_id)
    return {"status": "success"}


@router.patch("/{squad_id}/members/{user_id}")
async def update_squad_member_role(
    squad_id: str,
    user_id: str,
    req: UpdateMemberRoleRequest,
    auth_ctx: AuthorizedSquadContext = Depends(get_authorized_squad_context),
    repo: SquadsRepository = Depends(get_squads_repository),
):
    """Update a member's role (admin/owner only)."""
    _require_admin_or_owner(auth_ctx)
    res = repo.update_member_role(auth_ctx.squad_id, user_id, req.role)
    return {"data": res}


@router.patch("/{squad_id}/members/{user_id}/state")
async def update_member_chat_state(
    squad_id: str,
    user_id: str,
    req: SquadMemberStateUpdate,
    auth_ctx: AuthorizedSquadContext = Depends(get_authorized_squad_context),
    repo: SquadsRepository = Depends(get_squads_repository),
):
    """Update the authenticated member's own private chat state."""
    verified_user_id = _resolve_verified_user_id(auth_ctx, user_id)  # type: ignore[arg-type]
    res = repo.update_member_chat_state(auth_ctx.squad_id, verified_user_id, req.model_dump(exclude_unset=True))
    return {"data": res}


@router.put("/{squad_id}/tools")
async def update_squad_tools(
    squad_id: str,
    req: UpdateToolsRequest,
    auth_ctx: AuthorizedSquadContext = Depends(get_authorized_squad_context),
    repo: SquadsRepository = Depends(get_squads_repository),
):
    """Update connected MCP tools for a squad (admin/owner only)."""
    _require_admin_or_owner(auth_ctx)
    updated = repo.update_connected_tools(auth_ctx.squad_id, req.tools)
    return {"data": updated}
