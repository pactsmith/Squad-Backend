from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field, ConfigDict

class SquadBase(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None
    avatar_emoji: Optional[str] = "🚀"
    icon: Optional[str] = "hub"
    type: str = Field(default="group", pattern="^(group|direct)$")
    tags: Optional[List[str]] = Field(default_factory=list)
    governance: Optional[Dict[str, Any]] = None
    connected_tools: Optional[List[Dict[str, Any]]] = Field(default_factory=list)

class SquadCreate(SquadBase):
    owner_id: Optional[str] = None
    initial_member_ids: Optional[List[str]] = Field(default_factory=list)
    permanent_agent_ids: Optional[List[str]] = Field(default_factory=lambda: ["backend-eng", "qa-agent"])

class SquadUpdate(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None
    avatar_emoji: Optional[str] = None
    icon: Optional[str] = None
    tags: Optional[List[str]] = None
    governance: Optional[Dict[str, Any]] = None
    connected_tools: Optional[List[Dict[str, Any]]] = None

class SquadMemberBase(BaseModel):
    model_config = ConfigDict(extra="allow")
    squad_id: str
    user_id: str
    role: str = Field(default="member", pattern="^(owner|admin|member)$")

class SquadMemberStateUpdate(BaseModel):
    model_config = ConfigDict(extra="allow")
    is_pinned: Optional[bool] = None
    is_archived: Optional[bool] = None
    is_muted: Optional[bool] = None
    is_favourite: Optional[bool] = None
    is_unread: Optional[bool] = None
    cleared_at: Optional[str] = None

class SquadMemberResponse(SquadMemberBase):
    id: Optional[str] = None
    cleared_at: Optional[str] = None
    last_read_message_id: Optional[str] = None
    last_read_at: Optional[str] = None
    joined_at: Optional[str] = None
    profile: Optional[Dict[str, Any]] = None

class AddMemberRequest(BaseModel):
    user_id: str
    role: str = Field(default="member", pattern="^(owner|admin|member)$")

class UpdateMemberRoleRequest(BaseModel):
    role: str = Field(pattern="^(owner|admin|member)$")

class UpdateToolsRequest(BaseModel):
    tools: List[Dict[str, Any]]
