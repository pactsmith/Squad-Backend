from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.db.repositories.profiles_repo import ProfilesRepository, profiles_repo
from app.schemas.profile import PreferencesUpdateRequest, PresenceUpdateRequest, ProfileCreateOrUpdate
from app.security.auth import AuthenticatedPrincipal, get_authenticated_principal

router = APIRouter(prefix="/auth", tags=["Authentication & Profiles"])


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


def _sanitize_public_profile(profile: dict, is_self: bool) -> dict:
    sanitized = dict(profile)
    if not is_self:
        sanitized.pop("preferences", None)
    return sanitized


@router.get("/profile/{identifier}")
async def get_profile(
    identifier: str,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    repo: ProfilesRepository = Depends(get_profiles_repository),
):
    """Fetch user profile by UUID id, email, or @username (authenticated callers only)."""
    clean = identifier.strip().lstrip("@")
    profile = None

    if len(clean) == 36 and clean.count("-") == 4:
        profile = repo.get_by_id(clean)

    if not profile:
        profile = repo.get_by_username_or_email(clean)
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")

    is_self = str(profile.get("id")) == str(principal.user_id)
    return {"data": _sanitize_public_profile(profile, is_self)}


@router.get("/profiles/search")
async def search_profiles(
    q: str = Query("", description="Search term for username, full name, or email"),
    exclude_user_id: Optional[str] = Query(None, description="Optional user ID to exclude from results"),
    limit: int = Query(25, ge=1, le=100),
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    repo: ProfilesRepository = Depends(get_profiles_repository),
):
    """Search registered profiles (authenticated callers only; excludes private preferences)."""
    _ = principal
    results = repo.search(query=q, exclude_user_id=exclude_user_id, limit=limit)
    return {"data": results}


@router.post("/profiles/sync")
async def sync_profile(
    profile: ProfileCreateOrUpdate,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    repo: ProfilesRepository = Depends(get_profiles_repository),
):
    """Upsert only the authenticated user's own profile."""
    payload = profile.model_dump(exclude_unset=True)
    verified_user_id = _resolve_verified_user_id(principal, payload.get("id"))
    payload["id"] = verified_user_id
    data = repo.upsert(payload)
    return {"data": data}


@router.post("/preferences")
async def update_preferences(
    req: PreferencesUpdateRequest,
    user_id: Optional[str] = Query(None, description="Optional legacy user ID; must match verified token"),
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    repo: ProfilesRepository = Depends(get_profiles_repository),
):
    """Update preferences JSON only for the authenticated user."""
    verified_user_id = _resolve_verified_user_id(principal, user_id)
    updated = repo.update_preferences(verified_user_id, req.preferences)
    return {"data": updated}


@router.post("/presence")
async def update_presence(
    req: PresenceUpdateRequest,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    repo: ProfilesRepository = Depends(get_profiles_repository),
):
    """Update online/offline presence only for the authenticated user."""
    verified_user_id = _resolve_verified_user_id(principal, req.user_id)
    repo.update_presence(verified_user_id, req.is_online, req.last_seen_at)
    return {"status": "success"}
