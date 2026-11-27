from __future__ import annotations

import sys
import unittest
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.v1.integrations import (
    get_mcp_repository,
    mcp_exec_router,
    router as integrations_router,
)
from app.security.auth import InvalidAccessToken, get_access_token_verifier
from app.security.squad_access import SquadMembershipAuthorizer, get_squad_membership_authorizer

USER_A = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1")
USER_B = UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb2")
SQUAD_A = "squad-alpha"
SQUAD_B = "squad-beta"


class FakeTokenVerifier:
    def __init__(self, tokens: Mapping[str, UUID]) -> None:
        self.tokens = dict(tokens)

    def verify(self, access_token: str) -> UUID:
        if access_token not in self.tokens:
            raise InvalidAccessToken
        return self.tokens[access_token]


class FakeMembershipRepo:
    def __init__(self, rows: dict[tuple[str, str], dict[str, Any]]) -> None:
        self.rows = rows

    def get_membership(self, squad_id: str, user_id: str) -> Mapping[str, Any] | None:
        return self.rows.get((squad_id, user_id))


class FakeMcpRepo:
    def __init__(self) -> None:
        self.connections: dict[str, dict[str, Any]] = {
            "conn-a": {
                "id": "conn-a",
                "user_id": str(USER_A),
                "provider": "github",
                "name": "User A GitHub",
                "endpoint_url": None,
                "auth_type": "token",
                "status": "connected",
                "scopes": ["repo"],
                "discovered_tools": ["search_repositories"],
                "metadata": {"account": "user-a"},
                "created_at": "2026-11-27T00:00:00Z",
                "credentials": {"token": "fake-token-a"},
            },
            "conn-b": {
                "id": "conn-b",
                "user_id": str(USER_B),
                "provider": "slack",
                "name": "User B Slack",
                "endpoint_url": None,
                "auth_type": "token",
                "status": "connected",
                "scopes": ["channels:read"],
                "discovered_tools": ["list_channels"],
                "metadata": {"account": "user-b"},
                "created_at": "2026-11-27T00:00:00Z",
                "credentials": {"token": "fake-token-b"},
            },
        }
        self.logs: dict[str, dict[str, Any]] = {
            "log-a": {
                "id": "log-a",
                "user_id": str(USER_A),
                "connection_id": "conn-a",
                "provider": "github",
                "tool_name": "create_issue",
                "squad_id": SQUAD_A,
                "status": "pending_confirmation",
                "requires_confirmation": True,
                "is_confirmed": None,
                "created_at": "2026-11-27T00:01:00Z",
            },
            "log-b": {
                "id": "log-b",
                "user_id": str(USER_B),
                "connection_id": "conn-b",
                "provider": "slack",
                "tool_name": "send_message",
                "squad_id": SQUAD_B,
                "status": "pending_confirmation",
                "requires_confirmation": True,
                "is_confirmed": None,
                "created_at": "2026-11-27T00:01:00Z",
            },
        }

    @staticmethod
    def _sanitize(row: dict[str, Any]) -> dict[str, Any]:
        clean = deepcopy(row)
        clean.pop("credentials", None)
        clean.pop("encrypted_credentials", None)
        return clean

    def list_connections(self, user_id: str) -> list[dict[str, Any]]:
        return [
            self._sanitize(row)
            for row in self.connections.values()
            if row["user_id"] == user_id
        ]

    def get_connection(self, connection_id: str, user_id: str) -> dict[str, Any] | None:
        row = self.connections.get(connection_id)
        if row and row["user_id"] == user_id:
            return self._sanitize(row)
        return None

    def get_connection_by_provider(self, provider: str, user_id: str) -> dict[str, Any] | None:
        for row in self.connections.values():
            if row["provider"] == provider and row["user_id"] == user_id and row["status"] == "connected":
                return self._sanitize(row)
        return None

    def get_connection_internal(self, connection_id: str, user_id: str) -> dict[str, Any] | None:
        row = self.connections.get(connection_id)
        if row and row["user_id"] == user_id:
            return deepcopy(row)
        return None

    async def connect(
        self,
        user_id: str,
        provider: str,
        name: str,
        endpoint_url: str | None = None,
        auth_type: str = "token",
        credentials: dict[str, Any] | None = None,
        scopes: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        conn_id = f"conn-{user_id[-4:]}-{provider}"
        row = {
            "id": conn_id,
            "user_id": user_id,
            "provider": provider,
            "name": name,
            "endpoint_url": endpoint_url,
            "auth_type": auth_type,
            "status": "connected",
            "scopes": scopes or [],
            "discovered_tools": [],
            "metadata": metadata or {},
            "created_at": "2026-11-27T00:02:00Z",
            "credentials": credentials or {},
        }
        self.connections[conn_id] = row
        return self._sanitize(row)

    def disconnect(self, connection_id: str, user_id: str) -> bool:
        row = self.connections.get(connection_id)
        if row and row["user_id"] == user_id:
            del self.connections[connection_id]
            return True
        return False

    async def sync_tools(self, connection_id: str, user_id: str) -> dict[str, Any]:
        row = self.connections.get(connection_id)
        if not row or row["user_id"] != user_id:
            raise ValueError("Connection not found or unauthorized")
        return self._sanitize(row)

    def log_execution(
        self,
        user_id: str,
        provider: str,
        tool_name: str,
        connection_id: str | None = None,
        squad_id: str | None = None,
        status: str = "success",
        input_parameters: dict[str, Any] | None = None,
        output_result: dict[str, Any] | None = None,
        error_message: str | None = None,
        requires_confirmation: bool = False,
        is_confirmed: bool | None = None,
        duration_ms: int = 0,
    ) -> dict[str, Any]:
        log_id = f"log-{len(self.logs) + 1}"
        entry = {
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
        }
        self.logs[log_id] = entry
        return deepcopy(entry)

    def list_logs(self, user_id: str, limit: int = 40) -> list[dict[str, Any]]:
        rows = [deepcopy(row) for row in self.logs.values() if row["user_id"] == user_id]
        return rows[:limit]

    def get_log(self, log_id: str, user_id: str) -> dict[str, Any] | None:
        row = self.logs.get(log_id)
        if row and row["user_id"] == user_id:
            return deepcopy(row)
        return None

    def update_log_status(
        self,
        log_id: str,
        user_id: str,
        status: str,
        is_confirmed: bool,
    ) -> dict[str, Any] | None:
        row = self.logs.get(log_id)
        if row and row["user_id"] == user_id:
            row["status"] = status
            row["is_confirmed"] = is_confirmed
            return deepcopy(row)
        return None


class IntegrationsSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = FakeMcpRepo()
        membership_repo = FakeMembershipRepo(
            {
                (SQUAD_A, str(USER_A)): {
                    "squad_id": SQUAD_A,
                    "user_id": str(USER_A),
                    "role": "owner",
                },
                (SQUAD_B, str(USER_B)): {
                    "squad_id": SQUAD_B,
                    "user_id": str(USER_B),
                    "role": "owner",
                },
            }
        )
        verifier = FakeTokenVerifier(
            {
                "token-a": USER_A,
                "token-b": USER_B,
            }
        )

        app = FastAPI()
        app.include_router(integrations_router, prefix="/api/v1")
        app.include_router(mcp_exec_router, prefix="/api/v1")
        app.dependency_overrides[get_access_token_verifier] = lambda: verifier
        app.dependency_overrides[get_squad_membership_authorizer] = lambda: SquadMembershipAuthorizer(membership_repo)
        app.dependency_overrides[get_mcp_repository] = lambda: self.repo
        self.client = TestClient(app)

    def test_1_missing_authentication_rejected(self) -> None:
        endpoints = [
            ("GET", "/api/v1/integrations/marketplace"),
            ("GET", "/api/v1/integrations/connections"),
            ("POST", "/api/v1/integrations/connect", {"provider": "github"}),
            ("POST", "/api/v1/integrations/conn-a/disconnect"),
            ("DELETE", "/api/v1/integrations/conn-a"),
            ("POST", "/api/v1/integrations/conn-a/sync-tools"),
            ("GET", "/api/v1/integrations/logs"),
            ("POST", "/api/v1/integrations/ping", {"endpoint_url": "https://example.com/mcp"}),
            ("POST", "/api/v1/mcp/execute", {"provider": "github", "tool_name": "search_repositories"}),
            ("POST", "/api/v1/mcp/confirm-action", {"log_id": "log-a", "approved": False, "provider": "github", "tool_name": "create_issue"}),
        ]
        for method, path, *body in endpoints:
            kwargs = {"json": body[0]} if body else {}
            res = self.client.request(method, path, **kwargs)
            self.assertEqual(res.status_code, 401, f"Expected 401 for {method} {path}, got {res.status_code}")

    def test_2_invalid_token_rejected(self) -> None:
        headers = {"Authorization": "Bearer invalid-token"}
        res_conn = self.client.get("/api/v1/integrations/connections", headers=headers)
        res_logs = self.client.get("/api/v1/integrations/logs", headers=headers)
        res_ping = self.client.post(
            "/api/v1/integrations/ping",
            headers=headers,
            json={"endpoint_url": "https://example.com/mcp"},
        )
        self.assertEqual(res_conn.status_code, 401)
        self.assertEqual(res_logs.status_code, 401)
        self.assertEqual(res_ping.status_code, 401)

    def test_3_user_a_cannot_access_user_b_integrations_or_logs(self) -> None:
        headers_a = {"Authorization": "Bearer token-a"}
        conns_res = self.client.get("/api/v1/integrations/connections", headers=headers_a)
        self.assertEqual(conns_res.status_code, 200)
        conn_ids = [c["id"] for c in conns_res.json()["connections"]]
        self.assertEqual(conn_ids, ["conn-a"])
        self.assertNotIn("conn-b", conn_ids)

        logs_res = self.client.get("/api/v1/integrations/logs", headers=headers_a)
        self.assertEqual(logs_res.status_code, 200)
        log_ids = [l["id"] for l in logs_res.json()["logs"]]
        self.assertEqual(log_ids, ["log-a"])
        self.assertNotIn("log-b", log_ids)

        # User A cannot execute using User B's connection_id
        exec_res = self.client.post(
            "/api/v1/mcp/execute",
            headers=headers_a,
            json={
                "provider": "slack",
                "tool_name": "list_channels",
                "connection_id": "conn-b",
            },
        )
        self.assertEqual(exec_res.status_code, 404)

    def test_4_user_a_cannot_disconnect_sync_or_confirm_user_b_resources(self) -> None:
        headers_a = {"Authorization": "Bearer token-a"}

        res_disc = self.client.post("/api/v1/integrations/conn-b/disconnect", headers=headers_a)
        res_del = self.client.delete("/api/v1/integrations/conn-b", headers=headers_a)
        res_sync = self.client.post("/api/v1/integrations/conn-b/sync-tools", headers=headers_a)
        res_confirm = self.client.post(
            "/api/v1/mcp/confirm-action",
            headers=headers_a,
            json={
                "log_id": "log-b",
                "approved": True,
                "provider": "slack",
                "tool_name": "send_message",
            },
        )

        self.assertEqual(res_disc.status_code, 404)
        self.assertEqual(res_del.status_code, 404)
        self.assertEqual(res_sync.status_code, 404)
        self.assertEqual(res_confirm.status_code, 404)
        # Ensure User B's connection and log were untouched
        self.assertIn("conn-b", self.repo.connections)
        self.assertEqual(self.repo.logs["log-b"]["status"], "pending_confirmation")

    def test_5_authorized_user_accesses_own_connections_and_logs(self) -> None:
        headers_a = {"Authorization": "Bearer token-a"}

        mkt_res = self.client.get("/api/v1/integrations/marketplace", headers=headers_a)
        self.assertEqual(mkt_res.status_code, 200)
        self.assertEqual(mkt_res.json()["total_connected"], 1)

        conn_res = self.client.post(
            "/api/v1/integrations/connect",
            headers=headers_a,
            json={"provider": "notion", "name": "My Notion", "auth_type": "token", "credentials": {"token": "ntn-123"}},
        )
        self.assertEqual(conn_res.status_code, 200)
        self.assertEqual(conn_res.json()["connection"]["user_id"], str(USER_A))

        sync_res = self.client.post("/api/v1/integrations/conn-a/sync-tools", headers=headers_a)
        self.assertEqual(sync_res.status_code, 200)

        confirm_reject = self.client.post(
            "/api/v1/mcp/confirm-action",
            headers=headers_a,
            json={
                "log_id": "log-a",
                "approved": False,
                "provider": "github",
                "tool_name": "create_issue",
                "squad_id": SQUAD_A,
            },
        )
        self.assertEqual(confirm_reject.status_code, 200)
        self.assertEqual(confirm_reject.json()["status"], "rejected")

        disc_res = self.client.post("/api/v1/integrations/conn-a/disconnect", headers=headers_a)
        self.assertEqual(disc_res.status_code, 200)
        self.assertNotIn("conn-a", self.repo.connections)

    def test_6_spoofed_user_id_rejected(self) -> None:
        headers_a = {"Authorization": "Bearer token-a"}
        spoofed = str(USER_B)

        checks = [
            ("GET", f"/api/v1/integrations/marketplace?user_id={spoofed}"),
            ("GET", f"/api/v1/integrations/connections?user_id={spoofed}"),
            ("POST", "/api/v1/integrations/connect", {"user_id": spoofed, "provider": "github"}),
            ("POST", f"/api/v1/integrations/conn-a/disconnect?user_id={spoofed}"),
            ("POST", f"/api/v1/integrations/conn-a/sync-tools?user_id={spoofed}"),
            ("GET", f"/api/v1/integrations/logs?user_id={spoofed}"),
            ("POST", "/api/v1/mcp/execute", {"user_id": spoofed, "provider": "github", "tool_name": "search_repositories"}),
            ("POST", "/api/v1/mcp/confirm-action", {"user_id": spoofed, "log_id": "log-a", "approved": False, "provider": "github", "tool_name": "create_issue"}),
        ]
        for method, path, *body in checks:
            kwargs = {"json": body[0]} if body else {}
            res = self.client.request(method, path, headers=headers_a, **kwargs)
            self.assertEqual(res.status_code, 403, f"Expected 403 for spoofed user_id on {method} {path}, got {res.status_code}")
            self.assertEqual(res.json()["detail"]["code"], "user_identity_mismatch")

    def test_7_squad_membership_violation_rejected(self) -> None:
        headers_a = {"Authorization": "Bearer token-a"}

        exec_res = self.client.post(
            "/api/v1/mcp/execute",
            headers=headers_a,
            json={
                "provider": "github",
                "tool_name": "search_repositories",
                "squad_id": SQUAD_B,
            },
        )
        self.assertEqual(exec_res.status_code, 404)
        self.assertEqual(exec_res.json()["detail"]["code"], "squad_access_denied")

        confirm_res = self.client.post(
            "/api/v1/mcp/confirm-action",
            headers=headers_a,
            json={
                "log_id": "log-a",
                "approved": False,
                "provider": "github",
                "tool_name": "create_issue",
                "squad_id": SQUAD_B,
            },
        )
        self.assertEqual(confirm_res.status_code, 404)
        self.assertEqual(confirm_res.json()["detail"]["code"], "squad_access_denied")


if __name__ == "__main__":
    unittest.main()
