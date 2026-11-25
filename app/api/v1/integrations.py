import asyncio
from fastapi import APIRouter, HTTPException, Query, Path
from typing import Optional, Dict, Any, List
from datetime import datetime, timezone

from app.schemas.mcp import McpConnectRequest, McpExecuteRequest, McpConfirmRequest, McpPingRequest
from app.db.repositories.mcp_repo import mcp_repo
from app.services.mcp.client import BUILTIN_INTEGRATIONS_CATALOG, mcp_client

router = APIRouter(prefix="/integrations", tags=["Universal MCP Integrations & Tools"])

@router.get("/marketplace")
async def get_marketplace(user_id: str = Query(..., description="Current user ID to annotate connection states")):
    """
    Returns the comprehensive Integration Marketplace catalog (GitHub, Gmail, Drive, Slack, Notion, etc.)
    with real-time connection status for the requesting user.
    """
    user_conns = mcp_repo.list_connections(user_id)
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

    # Also include any custom MCP connections established by this user
    custom_conns = [c for c in user_conns if c.get("provider") == "custom"]

    return {
        "status": "success",
        "catalog": annotated_catalog,
        "custom_connections": custom_conns,
        "total_connected": len(user_conns)
    }

@router.get("/connections")
async def list_user_connections(user_id: str = Query(..., description="Active user ID")):
    """
    Returns all active MCP tool connections for the requesting user.
    Strictly isolated per-user; secrets are completely stripped.
    """
    connections = mcp_repo.list_connections(user_id)
    return {
        "status": "success",
        "connections": connections,
        "count": len(connections)
    }

@router.post("/connect")
async def connect_integration(req: McpConnectRequest):
    """
    Connects an external service (GitHub, Gmail, Slack, etc.) or a custom remote MCP server.
    Encrypts sensitive tokens/keys at rest and performs tool discovery.
    """
    try:
        connection = await mcp_repo.connect(
            user_id=req.user_id,
            provider=req.provider,
            name=req.name or req.provider.title(),
            endpoint_url=req.endpoint_url,
            auth_type=req.auth_type,
            credentials=req.credentials,
            scopes=req.scopes,
            metadata=req.metadata
        )
        return {
            "status": "success",
            "message": f"Successfully connected {connection.get('name')}",
            "connection": connection
        }
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to connect integration: {str(e)}")

@router.post("/{connection_id}/disconnect")
@router.delete("/{connection_id}")
async def disconnect_integration(
    connection_id: str = Path(..., description="Connection UUID"),
    user_id: str = Query(..., description="User ID owning the connection")
):
    """
    Revokes credentials and disconnects the integration for the user.
    """
    success = mcp_repo.disconnect(connection_id, user_id)
    if not success:
        # Check if already disconnected or not found
        conn = mcp_repo.get_connection(connection_id, user_id)
        if not conn:
            raise HTTPException(status_code=404, detail="Connection not found or unauthorized")
    return {
        "status": "success",
        "message": "Integration successfully disconnected and revoked"
    }

@router.post("/{connection_id}/sync-tools")
async def sync_connection_tools(
    connection_id: str = Path(..., description="Connection UUID"),
    user_id: str = Query(..., description="User ID owning the connection")
):
    """
    Re-runs MCP tool discovery (`tools/list`) on the remote server and updates cached tools.
    """
    try:
        updated = await mcp_repo.sync_tools(connection_id, user_id)
        return {
            "status": "success",
            "message": "Tools synchronized successfully",
            "connection": updated,
            "tools_count": len(updated.get("discovered_tools", []))
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to sync tools: {str(e)}")

@router.get("/logs")
async def get_execution_logs(
    user_id: str = Query(..., description="Active user ID"),
    limit: int = Query(30, description="Max logs to return")
):
    """
    Retrieves execution history and audit logs for the user's tools.
    """
    logs = mcp_repo.list_logs(user_id, limit=limit)
    return {
        "status": "success",
        "logs": logs,
        "count": len(logs)
    }

@router.post("/ping")
async def ping_mcp_endpoint(req: McpPingRequest):
    """
    Tests connectivity and latency to a remote MCP endpoint.
    """
    headers = {}
    if req.token:
        headers["Authorization"] = f"Bearer {req.token}"
    result = await mcp_client.ping_server(req.endpoint_url, headers)
    return {
        "status": "success",
        "ping": result
    }

# ==========================================
# TOOL EXECUTION & HUMAN-IN-THE-LOOP CONFIRMATION
# ==========================================
mcp_exec_router = APIRouter(prefix="/mcp", tags=["MCP Execution & Security"])

@mcp_exec_router.post("/execute")
async def execute_mcp_tool(req: McpExecuteRequest):
    """
    Executes an MCP tool call on behalf of the user.
    If the operation is sensitive (write, delete, mutate, send), prompts for confirmation first.
    """
    # 1. Fetch connection and decrypt credentials in backend memory
    conn = None
    if req.connection_id:
        conn = mcp_repo.get_connection_internal(req.connection_id, req.user_id)
    if not conn:
        conn = mcp_repo.get_connection_by_provider(req.provider, req.user_id)
        if conn:
            conn = mcp_repo.get_connection_internal(conn["id"], req.user_id)

    # 2. Check if tool is sensitive
    is_sensitive = mcp_client.is_sensitive_tool(req.tool_name)
    if is_sensitive:
        # Create a pending approval log
        log_entry = mcp_repo.log_execution(
            user_id=req.user_id,
            provider=req.provider,
            tool_name=req.tool_name,
            connection_id=conn.get("id") if conn else None,
            squad_id=req.squad_id,
            status="pending_confirmation",
            input_parameters=req.arguments,
            requires_confirmation=True,
            is_confirmed=None
        )
        return {
            "status": "pending_confirmation",
            "log_id": log_entry["id"],
            "tool_name": req.tool_name,
            "provider": req.provider,
            "arguments": req.arguments,
            "message": f"Action '{req.tool_name}' requires your confirmation before execution."
        }

    # 3. Safe operation: execute immediately
    start_time = asyncio.get_event_loop().time()
    try:
        res = await mcp_client.execute_tool(
            provider=req.provider,
            tool_name=req.tool_name,
            arguments=req.arguments,
            endpoint_url=conn.get("endpoint_url") if conn else None,
            credentials=conn.get("credentials") if conn else None
        )
        duration_ms = int((asyncio.get_event_loop().time() - start_time) * 1000)
        
        # Log execution
        mcp_repo.log_execution(
            user_id=req.user_id,
            provider=req.provider,
            tool_name=req.tool_name,
            connection_id=conn.get("id") if conn else None,
            squad_id=req.squad_id,
            status="success" if res.get("success") else "failed",
            input_parameters=req.arguments,
            output_result=res,
            duration_ms=duration_ms
        )

        return {
            "status": "success",
            "result": res,
            "duration_ms": duration_ms
        }
    except Exception as e:
        duration_ms = int((asyncio.get_event_loop().time() - start_time) * 1000)
        mcp_repo.log_execution(
            user_id=req.user_id,
            provider=req.provider,
            tool_name=req.tool_name,
            connection_id=conn.get("id") if conn else None,
            squad_id=req.squad_id,
            status="failed",
            input_parameters=req.arguments,
            error_message=str(e),
            duration_ms=duration_ms
        )
        raise HTTPException(status_code=500, detail=f"Tool execution failed: {str(e)}")

@mcp_exec_router.post("/confirm-action")
async def confirm_action(req: McpConfirmRequest):
    """
    User confirms (or rejects) a pending sensitive tool execution.
    """
    if not req.approved:
        mcp_repo.update_log_status(req.log_id, req.user_id, status="rejected", is_confirmed=False)
        return {
            "status": "rejected",
            "message": "Action was cancelled by user."
        }

    # User approved: proceed with execution
    conn = mcp_repo.get_connection_by_provider(req.provider, req.user_id)
    internal_conn = None
    if conn:
        internal_conn = mcp_repo.get_connection_internal(conn["id"], req.user_id)

    start_time = asyncio.get_event_loop().time()
    try:
        res = await mcp_client.execute_tool(
            provider=req.provider,
            tool_name=req.tool_name,
            arguments=req.arguments,
            endpoint_url=internal_conn.get("endpoint_url") if internal_conn else None,
            credentials=internal_conn.get("credentials") if internal_conn else None
        )
        duration_ms = int((asyncio.get_event_loop().time() - start_time) * 1000)

        mcp_repo.update_log_status(req.log_id, req.user_id, status="approved", is_confirmed=True)
        return {
            "status": "success",
            "result": res,
            "duration_ms": duration_ms,
            "message": "Action approved and executed successfully."
        }
    except Exception as e:
        duration_ms = int((asyncio.get_event_loop().time() - start_time) * 1000)
        mcp_repo.update_log_status(req.log_id, req.user_id, status="failed", is_confirmed=True)
        raise HTTPException(status_code=500, detail=f"Execution of approved action failed: {str(e)}")
