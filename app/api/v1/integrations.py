import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status

from app.db.repositories.mcp_repo import McpRepository, mcp_repo
from app.schemas.mcp import McpConfirmRequest, McpConnectRequest, McpExecuteRequest, McpPingRequest
from app.security.auth import AuthenticatedPrincipal, get_authenticated_principal
from app.security.squad_access import (
    SquadAccessDenied,
    SquadAuthorizationUnavailable,
    SquadMembershipAuthorizer,
    get_squad_membership_authorizer,
)
from app.services.mcp.client import BUILTIN_INTEGRATIONS_CATALOG, mcp_client

router = APIRouter(prefix="/integrations", tags=["Universal MCP Integrations & Tools"])
mcp_exec_router = APIRouter(prefix="/mcp", tags=["MCP Execution & Security"])


def get_mcp_repository() -> McpRepository:
    return mcp_repo


def _resolve_verified_user_id(
    principal: AuthenticatedPrincipal,
    supplied_user_id: Optional[str] = None,
) -> str:
    """Derive caller identity from the verified principal and reject spoofed user_id values."""
    verified_user_id = str(principal.user_id)
    if supplied_user_id is not None and supplied_user_id.strip() and supplied_user_id.strip() != verified_user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "user_identity_mismatch",
                "message": "Authenticated user does not match supplied user_id.",
            },
        )
    return verified_user_id


def _authorize_optional_squad(
    principal: AuthenticatedPrincipal,
    squad_id: Optional[str],
    authorizer: SquadMembershipAuthorizer,
) -> Optional[str]:
    """Verify server-side squad membership whenever a squad_id is scoped on an MCP operation."""
    if squad_id is None or not squad_id.strip():
        return None
    normalized_squad_id = squad_id.strip()
    try:
        ctx = authorizer.authorize(principal, normalized_squad_id)
        return ctx.squad_id
    except SquadAccessDenied:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "squad_access_denied",
                "message": "Squad not found or membership is required.",
            },
        ) from None
    except SquadAuthorizationUnavailable:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "squad_authorization_unavailable",
                "message": "Squad access could not be verified right now.",
            },
        ) from None


@router.get("/marketplace")
async def get_marketplace(
    user_id: Optional[str] = Query(default=None, description="Optional legacy user ID; must match verified token if provided"),
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    repo: McpRepository = Depends(get_mcp_repository),
):
    """
    Returns the Integration Marketplace catalog with real-time connection status
    for the authenticated user.
    """
    verified_user_id = _resolve_verified_user_id(principal, user_id)
    user_conns = repo.list_connections(verified_user_id)
    conn_map = {c["provider"]: c for c in user_conns}

    annotated_catalog = []
    for item in BUILTIN_INTEGRATIONS_CATALOG:
        entry = dict(item)
        conn = conn_map.get(item["provider"])
        entry["is_connected"] = bool(conn and conn.get("status") == "connected")
        entry["connection_id"] = conn.get("id") if conn else None
        entry["connected_at"] = conn.get("created_at") if conn else None
        entry["connected_name"] = conn.get("name") if conn else None
        entry["scopes_granted"] = conn.get("scopes") if conn else []
        entry["tools_count"] = len((conn.get("discovered_tools") if conn else None) or item.get("tools", []))
        annotated_catalog.append(entry)

    custom_conns = [c for c in user_conns if c.get("provider") == "custom"]

    return {
        "status": "success",
        "catalog": annotated_catalog,
        "custom_connections": custom_conns,
        "total_connected": len(user_conns),
    }


@router.get("/connections")
async def list_user_connections(
    user_id: Optional[str] = Query(default=None, description="Optional legacy user ID; must match verified token if provided"),
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    repo: McpRepository = Depends(get_mcp_repository),
):
    """
    Returns all active MCP tool connections for the authenticated user.
    Strictly isolated per-user; secrets are completely stripped.
    """
    verified_user_id = _resolve_verified_user_id(principal, user_id)
    connections = repo.list_connections(verified_user_id)
    return {
        "status": "success",
        "connections": connections,
        "count": len(connections),
    }


@router.post("/connect")
async def connect_integration(
    req: McpConnectRequest,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    repo: McpRepository = Depends(get_mcp_repository),
):
    """
    Connects an external service or a custom remote MCP server for the authenticated user.
    Encrypts sensitive tokens/keys at rest and performs tool discovery.
    """
    verified_user_id = _resolve_verified_user_id(principal, req.user_id)
    try:
        connection = await repo.connect(
            user_id=verified_user_id,
            provider=req.provider,
            name=req.name or req.provider.title(),
            endpoint_url=req.endpoint_url,
            auth_type=req.auth_type,
            credentials=req.credentials,
            scopes=req.scopes,
            metadata=req.metadata,
        )
        return {
            "status": "success",
            "message": f"Successfully connected {connection.get('name')}",
            "connection": connection,
        }
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to connect integration: {str(e)}")


@router.post("/{connection_id}/disconnect")
@router.delete("/{connection_id}")
async def disconnect_integration(
    connection_id: str = Path(..., description="Connection UUID"),
    user_id: Optional[str] = Query(default=None, description="Optional legacy user ID; must match verified token if provided"),
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    repo: McpRepository = Depends(get_mcp_repository),
):
    """
    Revokes credentials and disconnects the integration for the authenticated user.
    """
    verified_user_id = _resolve_verified_user_id(principal, user_id)
    success = repo.disconnect(connection_id, verified_user_id)
    if not success:
        conn = repo.get_connection(connection_id, verified_user_id)
        if not conn:
            raise HTTPException(status_code=404, detail="Connection not found or unauthorized")
    return {
        "status": "success",
        "message": "Integration successfully disconnected and revoked",
    }


@router.post("/{connection_id}/sync-tools")
async def sync_connection_tools(
    connection_id: str = Path(..., description="Connection UUID"),
    user_id: Optional[str] = Query(default=None, description="Optional legacy user ID; must match verified token if provided"),
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    repo: McpRepository = Depends(get_mcp_repository),
):
    """
    Re-runs MCP tool discovery (`tools/list`) on the remote server and updates cached tools.
    """
    verified_user_id = _resolve_verified_user_id(principal, user_id)
    try:
        updated = await repo.sync_tools(connection_id, verified_user_id)
        return {
            "status": "success",
            "message": "Tools synchronized successfully",
            "connection": updated,
            "tools_count": len(updated.get("discovered_tools", [])),
        }
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to sync tools: {str(e)}")


@router.get("/logs")
async def get_execution_logs(
    user_id: Optional[str] = Query(default=None, description="Optional legacy user ID; must match verified token if provided"),
    limit: int = Query(30, ge=1, le=200, description="Max logs to return"),
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    repo: McpRepository = Depends(get_mcp_repository),
):
    """
    Retrieves execution history and audit logs for the authenticated user's tools.
    """
    verified_user_id = _resolve_verified_user_id(principal, user_id)
    logs = repo.list_logs(verified_user_id, limit=limit)
    return {
        "status": "success",
        "logs": logs,
        "count": len(logs),
    }


@router.post("/ping")
async def ping_mcp_endpoint(
    req: McpPingRequest,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
):
    """
    Tests connectivity and latency to a remote MCP endpoint for an authenticated user.
    """
    _resolve_verified_user_id(principal)
    headers = {}
    if req.token:
        headers["Authorization"] = f"Bearer {req.token}"
    result = await mcp_client.ping_server(req.endpoint_url, headers)
    return {
        "status": "success",
        "ping": result,
    }


# ==========================================
# TOOL EXECUTION & HUMAN-IN-THE-LOOP CONFIRMATION
# ==========================================


@mcp_exec_router.post("/execute")
async def execute_mcp_tool(
    req: McpExecuteRequest,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    authorizer: SquadMembershipAuthorizer = Depends(get_squad_membership_authorizer),
    repo: McpRepository = Depends(get_mcp_repository),
):
    """
    Executes an MCP tool call on behalf of the authenticated user.
    If the operation is sensitive (write, delete, mutate, send), prompts for confirmation first.
    """
    verified_user_id = _resolve_verified_user_id(principal, req.user_id)
    authorized_squad_id = _authorize_optional_squad(principal, req.squad_id, authorizer)

    conn = None
    if req.connection_id:
        conn = repo.get_connection_internal(req.connection_id, verified_user_id)
        if not conn:
            raise HTTPException(status_code=404, detail="Connection not found or unauthorized")
    else:
        provider_conn = repo.get_connection_by_provider(req.provider, verified_user_id)
        if provider_conn:
            conn = repo.get_connection_internal(provider_conn["id"], verified_user_id)

    is_sensitive = mcp_client.is_sensitive_tool(req.tool_name)
    if is_sensitive:
        log_entry = repo.log_execution(
            user_id=verified_user_id,
            provider=req.provider,
            tool_name=req.tool_name,
            connection_id=conn.get("id") if conn else None,
            squad_id=authorized_squad_id,
            status="pending_confirmation",
            input_parameters=req.arguments,
            requires_confirmation=True,
            is_confirmed=None,
        )
        return {
            "status": "pending_confirmation",
            "log_id": log_entry["id"],
            "tool_name": req.tool_name,
            "provider": req.provider,
            "arguments": req.arguments,
            "message": f"Action '{req.tool_name}' requires your confirmation before execution.",
        }

    start_time = asyncio.get_event_loop().time()
    try:
        res = await mcp_client.execute_tool(
            provider=req.provider,
            tool_name=req.tool_name,
            arguments=req.arguments,
            endpoint_url=conn.get("endpoint_url") if conn else None,
            credentials=conn.get("credentials") if conn else None,
        )
        duration_ms = int((asyncio.get_event_loop().time() - start_time) * 1000)

        repo.log_execution(
            user_id=verified_user_id,
            provider=req.provider,
            tool_name=req.tool_name,
            connection_id=conn.get("id") if conn else None,
            squad_id=authorized_squad_id,
            status="success" if res.get("success") else "failed",
            input_parameters=req.arguments,
            output_result=res,
            duration_ms=duration_ms,
        )

        return {
            "status": "success",
            "result": res,
            "duration_ms": duration_ms,
        }
    except Exception as e:
        duration_ms = int((asyncio.get_event_loop().time() - start_time) * 1000)
        repo.log_execution(
            user_id=verified_user_id,
            provider=req.provider,
            tool_name=req.tool_name,
            connection_id=conn.get("id") if conn else None,
            squad_id=authorized_squad_id,
            status="failed",
            input_parameters=req.arguments,
            error_message=str(e),
            duration_ms=duration_ms,
        )
        raise HTTPException(status_code=500, detail=f"Tool execution failed: {str(e)}")


@mcp_exec_router.post("/confirm-action")
async def confirm_action(
    req: McpConfirmRequest,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    authorizer: SquadMembershipAuthorizer = Depends(get_squad_membership_authorizer),
    repo: McpRepository = Depends(get_mcp_repository),
):
    """
    Authenticated user confirms (or rejects) their own pending sensitive tool execution.
    """
    verified_user_id = _resolve_verified_user_id(principal, req.user_id)
    _authorize_optional_squad(principal, req.squad_id, authorizer)

    log_entry = repo.get_log(req.log_id, verified_user_id)
    if not log_entry:
        raise HTTPException(status_code=404, detail="Execution log not found or unauthorized")

    if log_entry.get("squad_id"):
        _authorize_optional_squad(principal, log_entry.get("squad_id"), authorizer)

    if not req.approved:
        repo.update_log_status(req.log_id, verified_user_id, status="rejected", is_confirmed=False)
        return {
            "status": "rejected",
            "message": "Action was cancelled by user.",
        }

    conn = repo.get_connection_by_provider(req.provider, verified_user_id)
    internal_conn = None
    if conn:
        internal_conn = repo.get_connection_internal(conn["id"], verified_user_id)

    start_time = asyncio.get_event_loop().time()
    try:
        res = await mcp_client.execute_tool(
            provider=req.provider,
            tool_name=req.tool_name,
            arguments=req.arguments,
            endpoint_url=internal_conn.get("endpoint_url") if internal_conn else None,
            credentials=internal_conn.get("credentials") if internal_conn else None,
        )
        duration_ms = int((asyncio.get_event_loop().time() - start_time) * 1000)

        repo.update_log_status(req.log_id, verified_user_id, status="approved", is_confirmed=True)
        return {
            "status": "success",
            "result": res,
            "duration_ms": duration_ms,
            "message": "Action approved and executed successfully.",
        }
    except Exception as e:
        repo.update_log_status(req.log_id, verified_user_id, status="failed", is_confirmed=True)
        raise HTTPException(status_code=500, detail=f"Execution of approved action failed: {str(e)}")
