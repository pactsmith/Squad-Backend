from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def test_runtime_dependencies_importable() -> None:
    """Verify that all runtime dependencies required by backend and Agent_WorkFlow are importable."""
    required_modules = [
        "fastapi",
        "uvicorn",
        "pydantic",
        "supabase",
        "httpx",
        "dotenv",
        "sse_starlette",
        "python_multipart",
        "jsonschema",
        "numpy",
        "onnxruntime",
        "tokenizers",
    ]
    for module_name in required_modules:
        mod = __import__(module_name)
        assert mod is not None, f"Module {module_name} failed to import"


def test_load_dotenv_uses_absolute_path() -> None:
    """Verify load_dotenv resolves the absolute path to Squad-Backend/.env regardless of CWD."""
    from app.config import ENV_PATH, settings

    assert ENV_PATH.is_absolute()
    assert ENV_PATH.name == ".env"
    assert (ENV_PATH.parent / "app").exists()
    assert settings.SUPABASE_URL is not None


def test_agent_service_pipeline_and_factory_initialization() -> None:
    """Verify AgentServicePipeline imports and build_default_chat_processing_service initializes without errors."""
    from app.services.chat_processing_service import (
        ChatProcessingService,
        _ensure_agent_workflow_on_path,
        build_default_chat_processing_service,
    )

    workflow_dir = _ensure_agent_workflow_on_path()
    assert workflow_dir.exists()
    assert str(workflow_dir) in sys.path

    from main import AgentServicePipeline

    assert AgentServicePipeline is not None

    service = build_default_chat_processing_service()
    assert isinstance(service, ChatProcessingService)


def test_real_get_chat_processing_service_dependency() -> None:
    """Verify real FastAPI get_chat_processing_service dependency initializes cleanly without overrides."""
    from app.api.v1.messages import get_chat_processing_service
    from app.services.chat_processing_service import ChatProcessingService

    service = get_chat_processing_service()
    assert isinstance(service, ChatProcessingService)


def test_fastapi_app_startup_and_health_check() -> None:
    """Verify FastAPI application instance loads cleanly and handles requests."""
    from app.main import app

    client = TestClient(app)
    response = client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert "status" in data or "message" in data or "version" in data
