from fastapi import APIRouter, HTTPException, Query
from typing import Optional, List, Dict, Any
from app.db.repositories.profiles_repo import profiles_repo
from app.schemas.profile import ProfileCreateOrUpdate, PresenceUpdateRequest, PreferencesUpdateRequest

router = APIRouter(prefix="/auth", tags=["Authentication & Profiles"])

@router.get("/profile/{identifier}")
async def get_profile(identifier: str):
    """Fetch user profile by UUID id, email, or @username."""
    clean = identifier.strip().lstrip("@")
    
    # Check if identifier looks like a UUID
    if len(clean) == 36 and clean.count("-") == 4:
        profile = profiles_repo.get_by_id(clean)
        if profile:
            return {"data": profile}

    profile = profiles_repo.get_by_username_or_email(clean)
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")
    return {"data": profile}

@router.get("/profiles/search")
async def search_profiles(
    q: str = Query("", description="Search term for username, full name, or email"),
    exclude_user_id: Optional[str] = Query(None, description="Optional user ID to exclude from results"),
    limit: int = Query(25, ge=1, le=100)
):
    """Search registered profiles."""
    results = profiles_repo.search(query=q, exclude_user_id=exclude_user_id, limit=limit)
    return {"data": results}

@router.post("/profiles/sync")
async def sync_profile(profile: ProfileCreateOrUpdate):
    """Upsert profile with preferences, online state, and role."""
    data = profiles_repo.upsert(profile.model_dump(exclude_unset=True))
    return {"data": data}

@router.post("/preferences")
async def update_preferences(req: PreferencesUpdateRequest, user_id: str = Query(..., description="User ID")):
    """Update profile preferences JSON (wallpaper, sounds, privacy, shortcuts)."""
    updated = profiles_repo.update_preferences(user_id, req.preferences)
    return {"data": updated}

@router.post("/presence")
async def update_presence(req: PresenceUpdateRequest):
    """Update online/offline presence and last_seen timestamp."""
    profiles_repo.update_presence(req.user_id, req.is_online, req.last_seen_at)
    return {"status": "success"}
