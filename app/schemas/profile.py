from typing import Optional, Dict, Any
from pydantic import BaseModel, Field, ConfigDict

class ProfileBase(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: Optional[str] = None
    email: Optional[str] = None
    username: Optional[str] = None
    full_name: Optional[str] = None
    name: Optional[str] = None
    role_title: Optional[str] = Field(default="Software Engineer")
    avatar_initials: Optional[str] = None
    avatar_url: Optional[str] = None
    bio: Optional[str] = None
    is_online: Optional[bool] = None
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
