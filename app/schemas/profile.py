from typing import Optional, Dict, Any
from pydantic import BaseModel, Field

class ProfileBase(BaseModel):
    email: str
    username: Optional[str] = None
    full_name: Optional[str] = None
    role_title: Optional[str] = Field(default="Software Engineer")
    avatar_initials: Optional[str] = None
    avatar_url: Optional[str] = None
    bio: Optional[str] = None
    is_online: Optional[bool] = True
    preferences: Optional[Dict[str, Any]] = Field(default_factory=dict)

class ProfileCreateOrUpdate(ProfileBase):
    pass

class ProfileResponse(ProfileBase):
    id: str
    last_seen_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

class PresenceUpdateRequest(BaseModel):
    user_id: str
    is_online: bool
    last_seen_at: Optional[str] = None

class PreferencesUpdateRequest(BaseModel):
    preferences: Dict[str, Any]
