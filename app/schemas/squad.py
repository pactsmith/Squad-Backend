from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field, ConfigDict, field_validator

SUPPORTED_PIPELINE_AGENT_IDS: tuple[str, ...] = ("tech-lead", "qa-agent", "product-mgr")
DEFAULT_SQUAD_AGENT_IDS: tuple[str, ...] = ("tech-lead", "qa-agent")


def validate_permanent_agent_ids(value: Any) -> List[str]:
    if not isinstance(value, (list, tuple)):
        raise ValueError("permanent_agent_ids must be a list")
    cleaned: List[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("permanent_agent_ids contains an invalid entry")
        if item in seen:
            raise ValueError("permanent_agent_ids contains duplicates")
        seen.add(item)
        cleaned.append(item)
    unsupported = [item for item in cleaned if item not in SUPPORTED_PIPELINE_AGENT_IDS]
    if unsupported:
        raise ValueError(f"unsupported permanent_agent_ids: {', '.join(unsupported)}")
    return cleaned


def normalize_permanent_agent_ids(value: Any) -> List[str]:
    if value is None:
        return list(DEFAULT_SQUAD_AGENT_IDS)
    return validate_permanent_agent_ids(value)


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
    permanent_agent_ids: Optional[List[str]] = Field(default_factory=lambda: list(DEFAULT_SQUAD_AGENT_IDS))

    @field_validator("permanent_agent_ids", mode="before")
    @classmethod
    def _validate_permanent_agent_ids(cls, value: Any) -> List[str]:
        return normalize_permanent_agent_ids(value)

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
    permanent_agent_ids: Optional[List[str]] = None

    @field_validator("permanent_agent_ids", mode="before")
    @classmethod
    def _validate_permanent_agent_ids(cls, value: Any) -> Optional[List[str]]:
        if value is None:
            return None
        return validate_permanent_agent_ids(value)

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


class DirectChatRequest(BaseModel):
    target_user_id: str = Field(..., min_length=1, description="Target participant user ID")
