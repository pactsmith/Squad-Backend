from __future__ import annotations

import time
from typing import Any
import pytest

from app.services.chat_processing_service import _ensure_agent_workflow_on_path
_ensure_agent_workflow_on_path()

from app.schemas.chat_processing import ChatProcessingRequest
from app.services.chat_processing_service import ChatProcessingService, build_default_chat_processing_service
from llm.client import LLMClient
from main import AgentServicePipeline
from orchestrator.embeddings import FakeEmbedder
from squad_loader import load_io


class MockGroupRepo:
    def __init__(self, config_map: dict[str, Any]) -> None:
        self.config_map = config_map

    def get_by_id(self, squad_id: str) -> dict[str, Any] | None:
        return self.config_map.get(squad_id)


class MockContextRepo:
    def __init__(self, messages_map: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.messages_map = messages_map or {}

    def fetch_messages(self, squad_id: str, limit: int = 25) -> list[dict[str, Any]]:
        return self.messages_map.get(squad_id, [])


def _make_service(
    squad_config: dict[str, Any],
    recent_messages: list[dict[str, Any]] | None = None,
    cooldown_tracker: Any | None = None,
) -> ChatProcessingService:
    squad_id = squad_config.get("id", "squad-test")
    group_repo = MockGroupRepo({squad_id: squad_config})
    context_repo = MockContextRepo({squad_id: recent_messages or []})
    default_settings = load_io("local_source").default_settings()

    pipeline = AgentServicePipeline(
        embedder=FakeEmbedder(),
        llm_client=LLMClient(provider="fake", fallback_order=("fake",)),
    )
    if cooldown_tracker is not None:
        pipeline.policy.cooldowns = cooldown_tracker

    return build_default_chat_processing_service(
        squads_repository=group_repo,
        messages_repository=context_repo,
        llm_client=pipeline.llm_client,
        embedder=pipeline.embedder,
    )


def test_tech_lead_mention_routes() -> None:
    """Verify that @tech-lead routes to Tech Lead with mode='reply'."""
    service = _make_service({
        "id": "sq-1",
        "permanent_agent_ids": ["tech-lead", "qa-agent", "product-mgr"],
    })
    req = ChatProcessingRequest(
        message_id="msg-1",
        squad_id="sq-1",
        sender_id="user-1",
        sender_name="Alice",
        text="@tech-lead please review our database migration",
    )
    res = service.process(req)
    assert res.processing_status == "completed"
    assert res.routing_status == "routed"
    assert "tech-lead" in res.selected_agent_ids
    assert len(res.replies) == 1
    assert res.replies[0].agent_id == "tech-lead"
    assert res.replies[0].mode == "reply"


def test_qa_agent_mention_routes() -> None:
    """Verify that @qa-agent routes to QA Agent with mode='reply'."""
    service = _make_service({
        "id": "sq-1",
        "permanent_agent_ids": ["tech-lead", "qa-agent", "product-mgr"],
    })
    req = ChatProcessingRequest(
        message_id="msg-2",
        squad_id="sq-1",
        sender_id="user-1",
        sender_name="Alice",
        text="@qa-agent what test scenarios should we cover for the payment gateway?",
    )
    res = service.process(req)
    assert res.processing_status == "completed"
    assert res.routing_status == "routed"
    assert "qa-agent" in res.selected_agent_ids
    assert len(res.replies) == 1
    assert res.replies[0].agent_id == "qa-agent"
    assert res.replies[0].mode == "reply"


def test_product_mgr_mention_routes() -> None:
    """Verify that @product-mgr routes to Product Manager with mode='reply'."""
    service = _make_service({
        "id": "sq-1",
        "permanent_agent_ids": ["tech-lead", "qa-agent", "product-mgr"],
    })
    req = ChatProcessingRequest(
        message_id="msg-3",
        squad_id="sq-1",
        sender_id="user-1",
        sender_name="Alice",
        text="@product-mgr can you summarize the sprint requirements?",
    )
    res = service.process(req)
    assert res.processing_status == "completed"
    assert res.routing_status == "routed"
    assert "product-mgr" in res.selected_agent_ids
    assert len(res.replies) == 1
    assert res.replies[0].agent_id == "product-mgr"
    assert res.replies[0].mode == "reply"


def test_ai_alias_routes_to_canonical_lead_agent() -> None:
    """Verify that @ai routes to tech-lead as the canonical general AI entry point."""
    service = _make_service({
        "id": "sq-1",
        "permanent_agent_ids": ["tech-lead", "qa-agent", "product-mgr"],
    })
    req = ChatProcessingRequest(
        message_id="msg-4",
        squad_id="sq-1",
        sender_id="user-1",
        sender_name="Alice",
        text="@ai what is the best architecture for websocket sync?",
    )
    res = service.process(req)
    assert res.processing_status == "completed"
    assert res.routing_status == "routed"
    assert "tech-lead" in res.selected_agent_ids
    assert len(res.replies) == 1
    assert res.replies[0].agent_id == "tech-lead"
    assert res.replies[0].mode == "reply"


def test_two_consecutive_explicit_mentions_within_30s_work() -> None:
    """Verify that an explicitly addressed agent is not blocked by the 30-second cooldown."""
    service = _make_service({
        "id": "sq-cooldown",
        "permanent_agent_ids": ["tech-lead"],
    })

    # Message 1 at t=100.0
    req1 = ChatProcessingRequest(
        message_id="msg-cd-1",
        squad_id="sq-cooldown",
        sender_id="user-1",
        sender_name="Alice",
        text="@tech-lead first question",
    )
    res1 = service.process(req1)
    assert res1.routing_status == "routed"
    assert len(res1.replies) == 1

    # Message 2 only 5 seconds later (well within 30-second cooldown)
    req2 = ChatProcessingRequest(
        message_id="msg-cd-2",
        squad_id="sq-cooldown",
        sender_id="user-1",
        sender_name="Alice",
        text="@tech-lead second question 5 seconds later",
    )
    res2 = service.process(req2)
    assert res2.routing_status == "routed"
    assert len(res2.replies) == 1
    assert res2.replies[0].agent_id == "tech-lead"


def test_genuine_human_to_human_mentions_remain_protected() -> None:
    """Verify that mentioning a known human participant is classified as human-to-human and silenced."""
    recent = [
        {
            "id": "msg-prior-1",
            "sender_id": "user-rohan",
            "sender_name": "Rohan Sharma",
            "text": "I will deploy the staging database later",
            "is_agent": False,
            "created_at": "2026-11-27T10:00:00Z",
        }
    ]
    service = _make_service(
        {"id": "sq-1", "permanent_agent_ids": ["tech-lead"]},
        recent_messages=recent,
    )
    req = ChatProcessingRequest(
        message_id="msg-h2h-1",
        squad_id="sq-1",
        sender_id="user-alice",
        sender_name="Alice",
        text="@rohan please make sure you run the migrations first",
    )
    res = service.process(req)
    assert res.routing_status == "silenced"
    assert res.silenced is True
    assert res.classification == "human_to_human"
    assert len(res.replies) == 0


def test_unknown_handle_does_not_suppress_blocker_message() -> None:
    """Verify that an unknown handle (like @team) does not kill a valid blocker message without human evidence."""
    service = _make_service({
        "id": "sq-1",
        "permanent_agent_ids": ["tech-lead"],
    })
    req = ChatProcessingRequest(
        message_id="msg-outage-1",
        squad_id="sq-1",
        sender_id="user-alice",
        sender_name="Alice",
        text="@team production database down with 502 bad gateway outage",
    )
    res = service.process(req)
    assert res.routing_status == "routed"
    assert "tech-lead" in res.selected_agent_ids
    assert res.classification == "blocker"
    assert len(res.replies) == 1


def test_empty_agent_configuration_returns_meaningful_status_when_mentioned() -> None:
    """Verify that mentioning an agent when permanent_agent_ids is empty returns no_executable_agents."""
    service = _make_service({
        "id": "sq-empty",
        "permanent_agent_ids": [],
    })
    req = ChatProcessingRequest(
        message_id="msg-empty-mention",
        squad_id="sq-empty",
        sender_id="user-alice",
        sender_name="Alice",
        text="@tech-lead please review the code",
    )
    res = service.process(req)
    assert res.routing_status == "no_executable_agents"
    assert res.error_code == "no_executable_agents"
    assert res.silenced is True
    assert len(res.replies) == 0


def test_unsupported_template_agent_id_returns_clear_result() -> None:
    """Verify that mentioning an unsupported template agent returns unsupported_agent and not human_to_human."""
    service = _make_service({
        "id": "sq-1",
        "permanent_agent_ids": ["tech-lead"],
    })
    req = ChatProcessingRequest(
        message_id="msg-unsupported-1",
        squad_id="sq-1",
        sender_id="user-alice",
        sender_name="Alice",
        text="@security-agent please review the auth token encryption",
    )
    res = service.process(req)
    assert res.routing_status == "unsupported_agent"
    assert res.error_code == "unsupported_agent"
    assert res.silenced is True
    assert res.classification == "unsupported_agent"
    assert len(res.replies) == 0
