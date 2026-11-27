from pydantic import BaseModel, Field, ConfigDict
from typing import Optional, List, Dict, Any

class McpConnectRequest(BaseModel):
    user_id: Optional[str] = Field(None, description="Optional legacy user ID; server derives identity from Bearer token")
    provider: str = Field(..., description="Provider identifier (github, gmail, gdrive, slack, notion, postgres, brave_search, custom)")
    name: Optional[str] = Field(None, description="Display name for the integration")
    endpoint_url: Optional[str] = Field(None, description="Endpoint URL for custom or remote MCP servers")
    auth_type: str = Field("token", description="Auth type: oauth, token, or none")
    credentials: Optional[Dict[str, Any]] = Field(default_factory=dict, description="Sensitive credentials (token, api_key, etc.) to be encrypted at rest")
    scopes: Optional[List[str]] = Field(default_factory=list, description="Requested or granted scopes")
    metadata: Optional[Dict[str, Any]] = Field(default_factory=dict, description="Non-sensitive metadata (username, email, account name)")

    model_config = ConfigDict(extra="allow")

class McpExecuteRequest(BaseModel):
    user_id: Optional[str] = Field(None, description="Optional legacy user ID; server derives identity from Bearer token")
    provider: str = Field(..., description="Provider ID")
    tool_name: str = Field(..., description="Exact tool name to execute")
    arguments: Dict[str, Any] = Field(default_factory=dict, description="Tool input arguments")
    squad_id: Optional[str] = Field(None, description="Optional squad conversation ID")
    connection_id: Optional[str] = Field(None, description="Specific connection ID if multiple exist")

    model_config = ConfigDict(extra="allow")

class McpConfirmRequest(BaseModel):
    user_id: Optional[str] = Field(None, description="Optional legacy user ID; server derives identity from Bearer token")
    log_id: str = Field(..., description="Audit log ID of the pending operation")
    approved: bool = Field(..., description="True to approve & execute, False to reject")
    provider: str = Field(..., description="Provider ID")
    tool_name: str = Field(..., description="Tool name")
    arguments: Dict[str, Any] = Field(default_factory=dict, description="Arguments for the approved action")
    squad_id: Optional[str] = Field(None, description="Squad ID")

    model_config = ConfigDict(extra="allow")

class McpPingRequest(BaseModel):
    endpoint_url: str
    token: Optional[str] = None
