from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field

class AgentDeliberationRequest(BaseModel):
    squad_id: str
    user_id: str
    prompt: str
    agent_id: Optional[str] = None
    context: Optional[Dict[str, Any]] = Field(default_factory=dict)

class AgentDeliberationResponse(BaseModel):
    status: str
    agent_id: str
    agent_name: str
    reply: str
    tool_used: Optional[str] = None
    tool_result: Optional[Dict[str, Any]] = None
    action_required: Optional[str] = None
    pending_action: Optional[Dict[str, Any]] = None
    actions: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    metadata: Optional[Dict[str, Any]] = Field(default_factory=dict)
