from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field, ConfigDict

class AttachmentItem(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: Optional[str] = None
    name: Optional[str] = None
    type: Optional[str] = None
    size: Optional[int] = None
    url: Optional[str] = None

class MessageCreate(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: Optional[str] = None
    squad_id: Optional[str] = None
    sender_id: Optional[str] = None
    sender_name: Optional[str] = "Member"
    sender_type: Optional[str] = Field(default="human", pattern="^(human|agent|system)$")
    role_title: Optional[str] = None
    role: Optional[str] = None
    content: Optional[str] = None
    text: Optional[str] = None
    type: Optional[str] = "message"
    is_agent: Optional[bool] = False
    agent_id: Optional[str] = None
    tool_used: Optional[Any] = None
    attachments: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    reply_to: Optional[Dict[str, Any]] = None
    reactions: Optional[Dict[str, Any]] = Field(default_factory=dict)
    forwarded: Optional[bool] = False

class MessageUpdate(BaseModel):
    model_config = ConfigDict(extra="allow")
    content: Optional[str] = None
    text: Optional[str] = None
    reactions: Optional[Dict[str, Any]] = None
    is_pinned: Optional[bool] = None
    is_starred: Optional[bool] = None
    forwarded: Optional[bool] = None

class ReactionToggleRequest(BaseModel):
    user_id: str
    emoji: str

class MarkReadRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    user_id: str
    message_ids: Optional[List[str]] = None
    squad_id: Optional[str] = None
    user_name: Optional[str] = None

class DeleteMessageRequest(BaseModel):
    user_id: str
    mode: str = Field(default="me", pattern="^(me|everyone)$")

class MessageResponse(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str
    squad_id: str
    sender_id: Optional[str] = None
    sender_name: str
    sender_type: str = "human"
    content: Optional[str] = None
    text: Optional[str] = None
    attachments: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    reactions: Optional[Dict[str, Any]] = Field(default_factory=dict)
    reply_to: Optional[Dict[str, Any]] = None
    is_pinned: Optional[bool] = False
    is_starred: Optional[bool] = False
    forwarded: Optional[bool] = False
    deleted_for: Optional[List[str]] = Field(default_factory=list)
    read_by: Optional[List[Any]] = Field(default_factory=list)
    delivered_to: Optional[List[Any]] = Field(default_factory=list)
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
