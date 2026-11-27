from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ReplyReference(BaseModel):
    """A reply target resolved from trusted, squad-scoped message storage."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    squad_id: str = Field(min_length=1)
    sender_id: str | None = None
    sender_name: str | None = None
    sender: str | None = None
    is_agent: bool | None = None
    agent_id: str | None = None
    text: str | None = None

    def to_pipeline_dict(self) -> dict[str, Any]:
        data = self.model_dump(mode="json", exclude={"sender", "squad_id"}, exclude_none=True)
        if not data.get("sender_name") and self.sender:
            data["sender_name"] = self.sender
        return data


class ConversationMessage(BaseModel):
    """A prior message loaded from trusted storage for the same squad."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    squad_id: str = Field(min_length=1)
    sender_id: str = Field(min_length=1)
    sender_name: str = Field(default="Member", min_length=1)
    text: str = ""
    created_at: datetime = Field(default_factory=_utc_now)
    is_agent: bool = False
    agent_id: str | None = None
    role_title: str = "Member"
    reply_to: ReplyReference | None = None

    @field_validator("created_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("created_at must include a timezone")
        return value


class ResolvedConversationContext(BaseModel):
    """Server-resolved history and reply target; never accepted in the request body."""

    model_config = ConfigDict(extra="forbid")

    recent: list[ConversationMessage] = Field(default_factory=list, max_length=50)
    reply_to: ReplyReference | None = None


class ChatProcessingRequest(BaseModel):
    """Validated current-message envelope, without agent configuration or history.

    An HTTP boundary must derive sender identity and role data from authentication
    and trusted membership/profile data before constructing this model.
    """

    model_config = ConfigDict(extra="forbid")

    message_id: str = Field(min_length=1)
    squad_id: str = Field(min_length=1)
    sender_id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    sender_name: str = Field(default="Member", min_length=1)
    role_title: str = "Member"
    created_at: datetime = Field(default_factory=_utc_now)
    reply_to_message_id: str | None = Field(default=None, min_length=1)

    @field_validator("created_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("created_at must include a timezone")
        return value


class ChatProcessingReply(BaseModel):
    agent_id: str
    mode: Literal["react", "suggest", "reply", "interrupt"]
    text: str = Field(min_length=1)
    reply_to_message_id: str | None = None
    reaction_emoji: str | None = None
    client_message_id: str | None = None


class ChatProcessingResult(BaseModel):
    message_id: str
    squad_id: str
    processing_status: Literal["completed", "failed"]
    routing_status: Literal["routed", "silenced", "passed", "error", "no_executable_agents", "unsupported_agent"]
    selected_agent_ids: list[str] = Field(default_factory=list)
    classification: str | None = None
    replies: list[ChatProcessingReply] = Field(default_factory=list)
    silenced: bool
    error_code: str | None = None
