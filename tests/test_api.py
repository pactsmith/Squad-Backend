import pytest
from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)

def test_health():
    res = client.get("/health")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "healthy"
    assert data["version"] == "1.0.0"

def test_root():
    res = client.get("/")
    assert res.status_code == 200
    data = res.json()
    assert data["name"] == "Squad Backend API"

def test_profiles_search():
    res = client.get("/api/v1/auth/profiles/search?q=test&limit=5")
    assert res.status_code == 200
    assert "data" in res.json()

def test_agent_deliberation():
    payload = {
        "squad_id": "00000000-0000-0000-0000-000000000000",
        "user_id": "c1111111-1111-1111-1111-111111111111",
        "prompt": "Verify system architecture and check DB indexes",
        "agent_id": "backend-eng"
    }
    res = client.post("/api/v1/squads/00000000-0000-0000-0000-000000000000/agents/deliberate", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "success"
    assert data["agent_id"] == "backend-eng"
    assert "Backend Engineer" in data["agent_name"]

def test_agent_stream():
    res = client.get("/api/v1/squads/00000000-0000-0000-0000-000000000000/agents/stream?prompt=test&user_id=c1111111-1111-1111-1111-111111111111")
    assert res.status_code == 200
    assert "text/event-stream" in res.headers["content-type"]

def test_squads_list():
    res = client.get("/api/v1/squads?user_id=c1111111-1111-1111-1111-111111111111")
    assert res.status_code == 200
    assert "data" in res.json()

def test_messages_get():
    res = client.get("/api/v1/squads/00000000-0000-0000-0000-000000000000/messages?limit=10")
    assert res.status_code == 200
    assert "data" in res.json()
