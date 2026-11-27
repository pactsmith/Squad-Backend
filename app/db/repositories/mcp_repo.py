import uuid
from typing import Optional, List, Dict, Any
from datetime import datetime, timezone
from app.db.session import supabase_client
from app.services.mcp.security import encrypt_credentials, decrypt_credentials, sanitize_connection
from app.services.mcp.client import BUILTIN_INTEGRATIONS_CATALOG, mcp_client

class McpRepository:
    def __init__(self, client=None):
        self.client = client or supabase_client

    def list_connections(self, user_id: str) -> List[Dict[str, Any]]:
        """
        Retrieves all MCP connections for a specific user.
        Credentials are encrypted at rest and sanitized before returning.
        """
        res = self.client.from_("user_mcp_connections").select("*").eq("user_id", user_id).order("created_at", desc=False).execute()
        rows = res.data or []
        return [sanitize_connection(r) for r in rows]

    def get_connection(self, connection_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        """
        Retrieves a sanitized connection by ID, verifying user ownership.
        """
        res = self.client.from_("user_mcp_connections").select("*").eq("id", connection_id).eq("user_id", user_id).limit(1).execute()
        rows = res.data if res else []
        if rows:
            return sanitize_connection(rows[0])
        return None

    def get_connection_by_provider(self, provider: str, user_id: str) -> Optional[Dict[str, Any]]:
        """
        Retrieves a connection by provider name for a user.
        """
        res = self.client.from_("user_mcp_connections").select("*").eq("provider", provider).eq("user_id", user_id).eq("status", "connected").limit(1).execute()
        rows = res.data if res else []
        if rows:
            return sanitize_connection(rows[0])
        return None

    def get_connection_internal(self, connection_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        """
        Internal method for tool execution: retrieves connection AND decrypts credentials.
        Never exposed across API boundaries!
        """
        res = self.client.from_("user_mcp_connections").select("*").eq("id", connection_id).eq("user_id", user_id).limit(1).execute()
        rows = res.data if res else []
        if not rows:
            return None
        raw = rows[0]
        raw["credentials"] = decrypt_credentials(raw.get("encrypted_credentials"))
        return raw

    async def connect(
        self,
        user_id: str,
        provider: str,
        name: str,
        endpoint_url: Optional[str] = None,
        auth_type: str = "token",
        credentials: Optional[Dict[str, Any]] = None,
        scopes: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Connects a provider or custom MCP server for a user:
        1. Discovers tools (from catalog or remote endpoint).
        2. Encrypts sensitive credentials.
        3. Upserts connection in user_mcp_connections table.
        """
        # Validate credentials with external provider
        validation = await mcp_client.validate_credentials(provider, credentials or {})

        # Discover tools
        tools = []
        catalog_entry = next((c for c in BUILTIN_INTEGRATIONS_CATALOG if c["provider"] == provider), None)
        if catalog_entry:
            tools = catalog_entry.get("tools", [])
            default_name = catalog_entry["name"]
        else:
            default_name = name or "Custom MCP Server"
            if endpoint_url:
                headers = {}
                if credentials and "token" in credentials:
                    headers["Authorization"] = f"Bearer {credentials['token']}"
                tools = await mcp_client.discover_tools(endpoint_url, headers)

        encrypted_creds = encrypt_credentials(credentials or {})
        conn_name = name or default_name
        meta = metadata or {}
        if validation.get("metadata"):
            meta.update(validation["metadata"])
        if validation.get("account"):
            meta["account"] = validation["account"]
        if credentials and "token" in credentials:
            meta["token_masked"] = credentials["token"][:4] + "..." if len(credentials["token"]) > 4 else "****"

        # Check existing connection for this user & provider
        existing = self.client.from_("user_mcp_connections").select("id").eq("user_id", user_id).eq("provider", provider).limit(1).execute()
        existing_rows = existing.data if existing else []
        
        now_iso = datetime.now(timezone.utc).isoformat()
        payload = {
            "user_id": user_id,
            "provider": provider,
            "name": conn_name,
            "endpoint_url": endpoint_url,
            "auth_type": auth_type,
            "encrypted_credentials": encrypted_creds,
            "status": "connected",
            "scopes": scopes or (catalog_entry.get("default_scopes") if catalog_entry else []),
            "discovered_tools": tools,
            "metadata": meta,
            "updated_at": now_iso
        }

        if existing_rows:
            conn_id = existing_rows[0]["id"]
            res = self.client.from_("user_mcp_connections").update(payload).eq("id", conn_id).eq("user_id", user_id).execute()
            saved = res.data[0] if res.data else payload
            saved["id"] = conn_id
        else:
            conn_id = str(uuid.uuid4())
            payload["id"] = conn_id
            payload["created_at"] = now_iso
            res = self.client.from_("user_mcp_connections").insert(payload).execute()
            saved = res.data[0] if res.data else payload

        return sanitize_connection(saved)

    def disconnect(self, connection_id: str, user_id: str) -> bool:
        """
        Disconnects/revokes an MCP connection for a user.
        """
        res = self.client.from_("user_mcp_connections").delete().eq("id", connection_id).eq("user_id", user_id).execute()
        return bool(res.data and len(res.data) > 0)

    async def sync_tools(self, connection_id: str, user_id: str) -> Dict[str, Any]:
        """
        Re-discovers and syncs tools for a connection.
        """
        conn = self.get_connection_internal(connection_id, user_id)
        if not conn:
            raise ValueError("Connection not found or unauthorized")

        tools = []
        if conn["provider"] == "custom" and conn.get("endpoint_url"):
            headers = {}
            creds = conn.get("credentials") or {}
            if "token" in creds:
                headers["Authorization"] = f"Bearer {creds['token']}"
            tools = await mcp_client.discover_tools(conn["endpoint_url"], headers)
        else:
            catalog_entry = next((c for c in BUILTIN_INTEGRATIONS_CATALOG if c["provider"] == conn["provider"]), None)
            tools = catalog_entry.get("tools", []) if catalog_entry else []

        now_iso = datetime.now(timezone.utc).isoformat()
        res = self.client.from_("user_mcp_connections").update({
            "discovered_tools": tools,
            "updated_at": now_iso
        }).eq("id", connection_id).eq("user_id", user_id).execute()
        
        return sanitize_connection(res.data[0] if res.data else conn)

    def log_execution(
        self,
        user_id: str,
        provider: str,
        tool_name: str,
        connection_id: Optional[str] = None,
        squad_id: Optional[str] = None,
        status: str = "success",
        input_parameters: Optional[Dict[str, Any]] = None,
        output_result: Optional[Dict[str, Any]] = None,
        error_message: Optional[str] = None,
        requires_confirmation: bool = False,
        is_confirmed: Optional[bool] = None,
        duration_ms: int = 0
    ) -> Dict[str, Any]:
        """
        Records an execution or pending approval in tool_execution_logs.
        """
        log_id = str(uuid.uuid4())
        payload = {
            "id": log_id,
            "user_id": user_id,
            "connection_id": connection_id,
            "provider": provider,
            "tool_name": tool_name,
            "squad_id": squad_id,
            "status": status,
            "input_parameters": input_parameters or {},
            "output_result": output_result or {},
            "error_message": error_message,
            "requires_confirmation": requires_confirmation,
            "is_confirmed": is_confirmed,
            "duration_ms": duration_ms,
            "created_at": datetime.now(timezone.utc).isoformat()
        }
        try:
            res = self.client.from_("tool_execution_logs").insert(payload).execute()
            return res.data[0] if res.data else payload
        except Exception:
            return payload

    def list_logs(self, user_id: str, limit: int = 40) -> List[Dict[str, Any]]:
        """
        Retrieves recent tool execution audit logs for a user.
        """
        res = self.client.from_("tool_execution_logs").select("*").eq("user_id", user_id).order("created_at", desc=True).limit(limit).execute()
        return res.data or []

    def get_log(self, log_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        """
        Retrieves an execution log entry by ID, verifying user ownership.
        """
        res = self.client.from_("tool_execution_logs").select("*").eq("id", log_id).eq("user_id", user_id).limit(1).execute()
        rows = res.data if res else []
        return rows[0] if rows else None

    def update_log_status(self, log_id: str, user_id: str, status: str, is_confirmed: bool) -> Optional[Dict[str, Any]]:
        """
        Updates confirmation status on a pending execution log.
        """
        res = self.client.from_("tool_execution_logs").update({
            "status": status,
            "is_confirmed": is_confirmed
        }).eq("id", log_id).eq("user_id", user_id).execute()
        return res.data[0] if res.data else None

mcp_repo = McpRepository()
