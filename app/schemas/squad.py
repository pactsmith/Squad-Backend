from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field

class SquadBase(BaseModel):
    name: str
    description: Optional[str] = None
    avatar_emoji: Optional[str] = "🚀"
    type: str = Field(default="group", pattern="^(group|direct)$")
    connected_tools: Optional[List[Dict[str, Any]]] = Field(default_factory=list)

class SquadCreate(SquadBase):
    owner_id: Optional[str] = None
    initial_member_ids: Optional[List[str]] = Field(default_factory=list)
    permanent_agent_ids: Optional[List[str]] = Field(default_factory=lambda: ["backend-eng", "qa-agent"])

class SquadUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    avatar_emoji: Optional[str] = None
    connected_tools: Optional[List[Dict[str, Any]]] = None

class SquadMemberBase(BaseModel):
    squad_id: str
    user_id: str
    role: str = Field(default="member", pattern="^(owner|admin|member)$")

class SquadMemberResponse(SquadMemberBase):
    id: str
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
