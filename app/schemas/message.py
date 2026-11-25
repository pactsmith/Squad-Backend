from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field

class AttachmentItem(BaseModel):
    id: Optional[str] = None
    name: Optional[str] = None
    type: Optional[str] = None
    size: Optional[int] = None
    url: Optional[str] = None

class MessageCreate(BaseModel):
    squad_id: str
    sender_id: Optional[str] = None
    sender_name: str
    sender_type: str = Field(default="human", pattern="^(human|agent|system)$")
    content: str
    attachments: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    reply_to: Optional[Dict[str, Any]] = None

class MessageUpdate(BaseModel):
    content: Optional[str] = None
    reactions: Optional[Dict[str, Any]] = None

class ReactionToggleRequest(BaseModel):
    user_id: str
    emoji: str

class MarkReadRequest(BaseModel):
    user_id: str
    message_ids: Optional[List[str]] = None
    squad_id: Optional[str] = None

class DeleteMessageRequest(BaseModel):
    user_id: str
    mode: str = Field(default="me", pattern="^(me|everyone)$")

class MessageResponse(BaseModel):
    id: str
    squad_id: str
    sender_id: Optional[str] = None
    sender_name: str
    sender_type: str
    content: str
    attachments: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    reactions: Optional[Dict[str, Any]] = Field(default_factory=dict)
    reply_to: Optional[Dict[str, Any]] = None
    is_pinned: Optional[bool] = False
    is_starred: Optional[bool] = False
    forwarded: Optional[bool] = False
    deleted_for: Optional[List[str]] = Field(default_factory=list)
    read_by: Optional[List[str]] = Field(default_factory=list)
    delivered_to: Optional[List[str]] = Field(default_factory=list)
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
