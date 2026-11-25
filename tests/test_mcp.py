import pytest
from fastapi.testclient import TestClient
from app.main import app
from app.services.mcp.security import encrypt_credentials, decrypt_credentials, sanitize_connection, mask_credential
from app.services.mcp.client import mcp_client, BUILTIN_INTEGRATIONS_CATALOG

client = TestClient(app)

def test_mcp_security_encryption():
    raw_creds = {"token": "ghp_secretToken1234567890", "refresh_token": "rt_987654321"}
    encrypted = encrypt_credentials(raw_creds)
    assert encrypted != ""
    assert "ghp_secretToken" not in encrypted
    
    decrypted = decrypt_credentials(encrypted)
    assert decrypted["token"] == raw_creds["token"]
    assert decrypted["refresh_token"] == raw_creds["refresh_token"]

    assert mask_credential("ghp_secretToken1234567890") == "ghp_...7890"

    raw_conn = {
        "id": "conn-123",
        "provider": "github",
        "encrypted_credentials": encrypted,
        "credentials": raw_creds
    }
    sanitized = sanitize_connection(raw_conn)
    assert "encrypted_credentials" not in sanitized
    assert "credentials" not in sanitized
    assert sanitized["metadata"]["has_credentials"] is True

def test_mcp_client_catalog():
    assert len(BUILTIN_INTEGRATIONS_CATALOG) >= 7
    providers = [p["provider"] for p in BUILTIN_INTEGRATIONS_CATALOG]
    assert "github" in providers
    assert "gmail" in providers
    assert "gdrive" in providers
    assert "slack" in providers
    assert "notion" in providers
    assert "postgres" in providers
    assert "brave_search" in providers

    assert mcp_client.is_sensitive_tool("gmail_send_email") is True
    assert mcp_client.is_sensitive_tool("gdrive_delete_file") is True
    assert mcp_client.is_sensitive_tool("github_create_pull_request") is True
    assert mcp_client.is_sensitive_tool("github_search_repositories") is False
    assert mcp_client.is_sensitive_tool("slack_read_messages") is False

def test_mcp_marketplace_endpoint():
    res = client.get("/api/v1/integrations/marketplace?user_id=u_test_user_1")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "success"
    assert len(data["catalog"]) >= 7
    github_item = next(i for i in data["catalog"] if i["provider"] == "github")
    assert "is_connected" in github_item
    assert "tools" in github_item

def test_mcp_connect_and_disconnect():
    test_uid = "u_test_user_1"
    # 1. Connect GitHub
    connect_payload = {
        "user_id": test_uid,
        "provider": "github",
        "name": "My Engineering GitHub",
        "auth_type": "token",
        "credentials": {"token": "ghp_testPersonalAccessToken123"},
        "metadata": {"username": "octocat"}
    }
    res = client.post("/api/v1/integrations/connect", json=connect_payload)
    assert res.status_code == 200
    conn = res.json()["connection"]
    assert conn["provider"] == "github"
    assert conn["name"] == "My Engineering GitHub"
    assert "encrypted_credentials" not in conn
    assert conn["status"] == "connected"
    conn_id = conn["id"]

    # 2. Check connections list
    res_list = client.get(f"/api/v1/integrations/connections?user_id={test_uid}")
    assert res_list.status_code == 200
    conns = res_list.json()["connections"]
    assert any(c["id"] == conn_id for c in conns)

    # 3. Disconnect
    res_disc = client.post(f"/api/v1/integrations/{conn_id}/disconnect?user_id={test_uid}")
    assert res_disc.status_code == 200
    assert res_disc.json()["status"] == "success"

def test_mcp_multi_user_isolation():
    u1 = "u_isolation_user_1"
    u2 = "u_isolation_user_2"

    # User 1 connects Slack
    client.post("/api/v1/integrations/connect", json={
        "user_id": u1,
        "provider": "slack",
        "name": "User1 Slack",
        "auth_type": "token",
        "credentials": {"token": "xoxb-u1-token"}
    })

    # User 2 should NOT see User 1's Slack connection
    res2 = client.get(f"/api/v1/integrations/connections?user_id={u2}")
    assert res2.status_code == 200
    u2_conns = res2.json()["connections"]
    assert not any(c.get("name") == "User1 Slack" for c in u2_conns)

def test_mcp_safe_tool_execution():
    test_uid = "u_exec_user"
    exec_payload = {
        "user_id": test_uid,
        "provider": "github",
        "tool_name": "github_search_repositories",
        "arguments": {"query": "machine learning"}
    }
    res = client.post("/api/v1/mcp/execute", json=exec_payload)
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "success"
    assert "result" in data
    assert data["result"]["success"] is True

def test_mcp_sensitive_tool_confirmation_workflow():
    test_uid = "u_confirm_user"
    # Step 1: Request sensitive tool (send email)
    exec_payload = {
        "user_id": test_uid,
        "provider": "gmail",
        "tool_name": "gmail_send_email",
        "arguments": {
            "to": "security@company.com",
            "subject": "Production Notice",
            "body": "System update scheduled."
        }
    }
    res = client.post("/api/v1/mcp/execute", json=exec_payload)
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "pending_confirmation"
    assert "log_id" in data
    log_id = data["log_id"]

    # Step 2: Confirm operation
    confirm_payload = {
        "user_id": test_uid,
        "log_id": log_id,
        "approved": True,
        "provider": "gmail",
        "tool_name": "gmail_send_email",
        "arguments": exec_payload["arguments"]
    }
    res_conf = client.post("/api/v1/mcp/confirm-action", json=confirm_payload)
    assert res_conf.status_code == 200
    conf_data = res_conf.json()
    assert conf_data["status"] == "success"
    assert conf_data["result"]["action_confirmed"] is True

def test_agent_deliberation_with_mcp_tool():
    test_uid = "u_agent_user"
    # Connect GitHub for this user
    client.post("/api/v1/integrations/connect", json={
        "user_id": test_uid,
        "provider": "github",
        "name": "GitHub Core",
        "auth_type": "token",
        "credentials": {"token": "ghp_sample"}
    })

    # User asks AI about github issues
    delib_payload = {
        "squad_id": "00000000-0000-0000-0000-000000000000",
        "user_id": test_uid,
        "prompt": "Check the open issues on our github repo",
        "agent_id": "workspace-router"
    }
    res = client.post("/api/v1/squads/00000000-0000-0000-0000-000000000000/agents/deliberate", json=delib_payload)
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "success"
    assert data.get("tool_used") == "github_list_issues"
    assert "GitHub Core" in data["reply"]
