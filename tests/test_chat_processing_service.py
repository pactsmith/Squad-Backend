from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping

import pytest
from pydantic import ValidationError

AGENT_WORKFLOW_DIR = Path(__file__).resolve().parents[1] / "Agent_WorkFlow"
if str(AGENT_WORKFLOW_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_WORKFLOW_DIR))

from app.schemas.chat_processing import ChatProcessingRequest
from app.schemas.squad import SquadCreate
from app.services.chat_processing_service import ChatProcessingService
from llm.client import LLMClient, LLMError
from main import AgentServicePipeline
from orchestrator.embeddings import FakeEmbedder
from squad_loader import load_io


default_pipeline_settings = load_io("local_source").default_settings


class FixtureGroupConfigRepository:
    def __init__(self, groups: Mapping[str, Mapping[str, Any]]) -> None:
        self.groups = groups

    def get_group_config(self, squad_id: str) -> Mapping[str, Any] | None:
        config = self.groups.get(squad_id)
        return deepcopy(config) if config is not None else None


class FixtureConversationContextRepository:
    def __init__(self, contexts: Mapping[str, Mapping[str, Any]] | None = None) -> None:
        self.contexts = contexts or {}

    def get_context(
        self,
        *,
        squad_id: str,
        message_id: str,
        reply_to_message_id: str | None,
    ) -> Mapping[str, Any] | None:
        context = self.contexts.get(squad_id)
        return deepcopy(context) if context is not None else None


class CountingPipeline:
    def __init__(self, pipeline: Any) -> None:
        self.pipeline = pipeline
        self.agents = pipeline.agents
        self.calls: list[dict[str, Any]] = []

    def process_turn(self, payload: dict[str, Any], *, write_to_io: bool = False) -> dict[str, Any]:
        self.calls.append(deepcopy(payload))
        assert write_to_io is False
        return self.pipeline.process_turn(payload, write_to_io=write_to_io)


class RecordingPipeline:
    def __init__(self, agents: Mapping[str, Any]) -> None:
        self.agents = agents
        self.calls: list[dict[str, Any]] = []

    def process_turn(self, payload: dict[str, Any], *, write_to_io: bool = False) -> dict[str, Any]:
        self.calls.append(deepcopy(payload))
        assert write_to_io is False
        return {
            "squad_id": payload["squad_id"],
            "message_id": payload["message"]["id"],
            "decisions": [],
            "replies": [],
            "silenced": True,
            "latency_ms": 0.1,
        }


class FailingPipeline:
    def __init__(self, agents: Mapping[str, Any]) -> None:
        self.agents = agents
        self.calls = 0

    def process_turn(self, payload: dict[str, Any], *, write_to_io: bool = False) -> dict[str, Any]:
        self.calls += 1
        raise RuntimeError("private provider details must not escape")


class FixedResultPipeline:
    def __init__(self, agents: Mapping[str, Any], result: Any) -> None:
        self.agents = agents
        self.result = result
        self.calls = 0

    def process_turn(self, payload: dict[str, Any], *, write_to_io: bool = False) -> Any:
        self.calls += 1
        assert write_to_io is False
        return deepcopy(self.result)


def _pipeline() -> AgentServicePipeline:
    return AgentServicePipeline(
        embedder=FakeEmbedder(),
        llm_client=LLMClient(provider="fake", fallback_order=("fake",)),
    )


def _service(
    groups: Mapping[str, Mapping[str, Any]],
    pipeline: Any | None = None,
    contexts: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[ChatProcessingService, Any]:
    active_pipeline = pipeline or CountingPipeline(_pipeline())
    service = ChatProcessingService(
        group_config_repository=FixtureGroupConfigRepository(groups),
        conversation_context_repository=FixtureConversationContextRepository(contexts),
        pipeline=active_pipeline,
        default_pipeline_settings=default_pipeline_settings(),
    )
    return service, active_pipeline


def _request(
    squad_id: str,
    message_id: str,
    text: str,
    *,
    reply_to_message_id: str | None = None,
) -> ChatProcessingRequest:
    return ChatProcessingRequest(
        squad_id=squad_id,
        message_id=message_id,
        sender_id="local-user",
        sender_name="Local User",
        text=text,
        reply_to_message_id=reply_to_message_id,
    )


def test_service_routes_supported_agent_through_existing_pipeline_once() -> None:
    service, pipeline = _service(
        {
            "squad-a": {
                "permanent_agent_ids": ["tech-lead"],
                "agent_settings": [],
                "governance": {"allowMemberAgentInvoking": True},
            }
        }
    )

    result = service.process(
        _request("squad-a", "message-a", "@tech-lead please inspect the production 502 error")
    )

    assert result.processing_status == "completed"
    assert result.routing_status == "routed"
    assert result.message_id == "message-a"
    assert result.squad_id == "squad-a"
    assert result.selected_agent_ids == ["tech-lead"]
    assert result.classification == "blocker"
    assert result.replies[0].agent_id == "tech-lead"
    assert len(pipeline.calls) == 1
    assert pipeline.calls[0]["message"]["id"] == "message-a"
    assert pipeline.calls[0]["squad_id"] == "squad-a"
    assert pipeline.pipeline.llm_client.fallback_order == ("fake",)


def test_duplicate_request_exposes_only_process_local_silence_behavior() -> None:
    service, pipeline = _service(
        {"squad-a": {"permanent_agent_ids": ["tech-lead"], "agent_settings": []}}
    )
    request = _request("squad-a", "duplicate-message", "@tech-lead inspect the production 502")

    first = service.process(request)
    duplicate = service.process(request)

    assert first.routing_status == "routed"
    assert duplicate.routing_status == "silenced"
    assert duplicate.message_id == first.message_id
    assert duplicate.squad_id == first.squad_id
    assert len(pipeline.calls) == 2


def test_server_resolved_context_and_reply_reference_are_normalized() -> None:
    base_pipeline = _pipeline()
    pipeline = RecordingPipeline(base_pipeline.agents)
    service, _ = _service(
        {"squad-a": {"permanent_agent_ids": ["tech-lead"], "agent_settings": []}},
        pipeline,
        contexts={
            "squad-a": {
                "recent": [
                    {
                        "id": "agent-message",
                        "squad_id": "squad-a",
                        "sender_id": "agent-user",
                        "sender_name": "Tech Lead",
                        "text": "Check the 502 error",
                        "created_at": "2026-01-01T00:00:00Z",
                        "is_agent": True,
                        "agent_id": "tech-lead",
                    }
                ],
                "reply_to": {
                    "id": "agent-message",
                    "squad_id": "squad-a",
                    "sender": "Tech Lead",
                    "is_agent": True,
                    "agent_id": "tech-lead",
                    "text": "Check the 502 error",
                },
            }
        },
    )

    result = service.process(
        _request(
            "squad-a",
            "message-reply",
            "following up",
            reply_to_message_id="agent-message",
        )
    )

    assert result.message_id == "message-reply"
    assert pipeline.calls[0]["message"]["reply_to"] == {
        "id": "agent-message",
        "is_agent": True,
        "agent_id": "tech-lead",
        "text": "Check the 502 error",
        "sender_name": "Tech Lead",
    }
    assert pipeline.calls[0]["recent"][0]["squad_id"] == "squad-a"
    assert pipeline.calls[0]["recent"][0]["id"] == "agent-message"


@pytest.mark.parametrize(
    "untrusted_context",
    [
        {"conversation_context": []},
        {"reply_to": {"id": "agent-message", "squad_id": "squad-a", "is_agent": True}},
    ],
)
def test_request_rejects_client_supplied_resolved_context(
    untrusted_context: dict[str, Any],
) -> None:
    payload: dict[str, Any] = {
        "squad_id": "squad-a",
        "message_id": "message-a",
        "sender_id": "local-user",
        "text": "follow up",
        **untrusted_context,
    }

    with pytest.raises(ValidationError):
        ChatProcessingRequest.model_validate(payload)


def test_cross_squad_server_context_is_rejected_before_pipeline_call() -> None:
    pipeline = RecordingPipeline(_pipeline().agents)
    service, _ = _service(
        {"squad-a": {"permanent_agent_ids": ["tech-lead"], "agent_settings": []}},
        pipeline,
        contexts={
            "squad-a": {
                "recent": [
                    {
                        "id": "other-squad-message",
                        "squad_id": "squad-b",
                        "sender_id": "user-b",
                        "sender_name": "Other User",
                        "text": "cross-squad context",
                        "created_at": "2026-01-01T00:00:00Z",
                    }
                ]
            }
        },
    )

    result = service.process(_request("squad-a", "message-a", "check this"))

    assert result.error_code == "invalid_conversation_context"
    assert pipeline.calls == []


def test_unresolved_or_mismatched_reply_reference_is_rejected() -> None:
    pipeline = RecordingPipeline(_pipeline().agents)
    service, _ = _service(
        {"squad-a": {"permanent_agent_ids": ["tech-lead"], "agent_settings": []}},
        pipeline,
        contexts={
            "squad-a": {
                "reply_to": {
                    "id": "different-message",
                    "squad_id": "squad-a",
                    "is_agent": True,
                    "agent_id": "tech-lead",
                }
            }
        },
    )

    result = service.process(
        _request("squad-a", "message-a", "follow up", reply_to_message_id="expected-message")
    )

    assert result.error_code == "invalid_conversation_context"
    assert pipeline.calls == []


def test_service_normalizes_fake_agent_pass_without_reply() -> None:
    service, pipeline = _service(
        {"squad-a": {"permanent_agent_ids": ["tech-lead"], "agent_settings": []}}
    )

    result = service.process(
        _request("squad-a", "message-pass", "@tech-lead inspect the production 502 [pass_test]")
    )

    assert result.processing_status == "completed"
    assert result.routing_status == "passed"
    assert result.silenced is True
    assert result.replies == []
    assert result.selected_agent_ids == ["tech-lead"]
    assert len(pipeline.calls) == 1


def test_empty_agent_configuration_is_explicit_silence_and_still_uses_pipeline() -> None:
    service, pipeline = _service(
        {"squad-empty": {"permanent_agent_ids": [], "agent_settings": []}}
    )

    result = service.process(_request("squad-empty", "message-empty", "please review this"))

    assert result.processing_status == "completed"
    assert result.routing_status == "silenced"
    assert result.silenced is True
    assert result.selected_agent_ids == []
    assert result.replies == []
    assert len(pipeline.calls) == 1
    assert pipeline.calls[0]["agents"] == []


def test_missing_agent_configuration_defaults_to_explicit_silence() -> None:
    service, pipeline = _service({"squad-missing": {}})

    result = service.process(_request("squad-missing", "message-missing", "please review this"))

    assert result.processing_status == "completed"
    assert result.routing_status == "silenced"
    assert result.silenced is True
    assert result.selected_agent_ids == []
    assert len(pipeline.calls) == 1
    assert pipeline.calls[0]["agents"] == []


def test_invalid_agent_configuration_returns_stable_error() -> None:
    service, pipeline = _service(
        {"squad-invalid": {"permanent_agent_ids": "tech-lead", "agent_settings": []}}
    )

    result = service.process(_request("squad-invalid", "message-invalid", "check this"))

    assert result.processing_status == "failed"
    assert result.error_code == "invalid_group_configuration"
    assert pipeline.calls == []


def test_unsupported_agent_id_returns_safe_error_without_pipeline_call() -> None:
    service, pipeline = _service(
        {"squad-bad": {"permanent_agent_ids": ["backend-eng"], "agent_settings": []}}
    )

    result = service.process(_request("squad-bad", "message-bad", "check this"))

    assert result.processing_status == "failed"
    assert result.error_code == "unsupported_agent_configuration"
    assert result.message_id == "message-bad"
    assert result.squad_id == "squad-bad"
    assert pipeline.calls == []


def test_backend_default_group_configuration_resolves_to_approved_pipeline_agents() -> None:
    default_group = SquadCreate().model_dump()
    assert default_group["permanent_agent_ids"] == ["tech-lead", "qa-agent"]

    service, pipeline = _service({"new-group": default_group})

    result = service.process(_request("new-group", "message-default", "please review this"))

    assert result.processing_status == "completed"
    assert result.squad_id == "new-group"
    assert result.message_id == "message-default"
    assert len(pipeline.calls) == 1
    assert [agent["id"] for agent in pipeline.calls[0]["agents"]] == ["tech-lead", "qa-agent"]


def test_two_groups_resolve_isolated_agents_and_settings() -> None:
    base_pipeline = _pipeline()
    pipeline = RecordingPipeline(base_pipeline.agents)
    service, _ = _service(
        {
            "squad-tech": {
                "permanent_agent_ids": ["tech-lead"],
                "agent_settings": [
                    {
                        "agent_id": "tech-lead",
                        "enabled": True,
                        "max_msgs_per_10min": 2,
                        "cooldown_sec": 12,
                    }
                ],
                "pipeline_settings": {"wait_before_speaking_sec": 3},
            },
            "squad-qa": {
                "permanent_agent_ids": ["qa-agent"],
                "agent_settings": [
                    {
                        "agent_id": "qa-agent",
                        "enabled": True,
                        "max_msgs_per_10min": 5,
                        "cooldown_sec": 0,
                    }
                ],
                "pipeline_settings": {"wait_before_speaking_sec": 9},
            },
        },
        pipeline,
    )

    result_a = service.process(_request("squad-tech", "message-tech", "502 error"))
    result_b = service.process(_request("squad-qa", "message-qa", "test regression"))

    assert result_a.squad_id == "squad-tech"
    assert result_b.squad_id == "squad-qa"
    assert len(pipeline.calls) == 2
    config_a, config_b = pipeline.calls
    assert [agent["id"] for agent in config_a["agents"]] == ["tech-lead"]
    assert [agent["id"] for agent in config_b["agents"]] == ["qa-agent"]
    assert config_a["agents"][0]["cooldown_sec"] == 12
    assert config_b["agents"][0]["cooldown_sec"] == 0
    assert config_a["settings"]["wait_before_speaking_sec"] == 3
    assert config_b["settings"]["wait_before_speaking_sec"] == 9


def test_pipeline_exception_returns_stable_error_without_internal_details() -> None:
    base_pipeline = _pipeline()
    pipeline = FailingPipeline(base_pipeline.agents)
    service, _ = _service(
        {"squad-a": {"permanent_agent_ids": ["tech-lead"], "agent_settings": []}},
        pipeline,
    )

    result = service.process(_request("squad-a", "message-error", "check this"))

    assert pipeline.calls == 1
    assert result.processing_status == "failed"
    assert result.routing_status == "error"
    assert result.error_code == "pipeline_error"
    assert "private provider details" not in result.model_dump_json()


@pytest.mark.parametrize(
    "reply",
    [
        {"mode": "reply", "text": "answer"},
        {"agent": "tech-lead", "text": "answer"},
        {"agent": "tech-lead", "mode": "reply"},
    ],
)
def test_missing_required_reply_field_returns_stable_pipeline_result_error(
    reply: dict[str, Any],
) -> None:
    base_pipeline = _pipeline()
    pipeline = FixedResultPipeline(
        base_pipeline.agents,
        {
            "squad_id": "squad-a",
            "message_id": "message-malformed",
            "decisions": [],
            "replies": [reply],
        },
    )
    service, _ = _service(
        {"squad-a": {"permanent_agent_ids": ["tech-lead"], "agent_settings": []}},
        pipeline,
    )

    result = service.process(_request("squad-a", "message-malformed", "check this"))

    assert pipeline.calls == 1
    assert result.error_code == "invalid_pipeline_result"
    assert "answer" not in result.model_dump_json()


def test_malformed_top_level_pipeline_result_returns_stable_error() -> None:
    base_pipeline = _pipeline()
    pipeline = FixedResultPipeline(base_pipeline.agents, ["not", "an", "object"])
    service, _ = _service(
        {"squad-a": {"permanent_agent_ids": ["tech-lead"], "agent_settings": []}},
        pipeline,
    )

    result = service.process(_request("squad-a", "message-malformed-top", "check this"))

    assert pipeline.calls == 1
    assert result.error_code == "invalid_pipeline_result"


def test_fake_provider_failure_never_uses_environment_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    attempted_providers: list[str] = []

    def fail_fake(self: LLMClient, system: str, messages: Any, stream: bool) -> tuple[str, str]:
        raise LLMError("simulated fake-provider failure")

    def record_remote(self: LLMClient, system: str, messages: Any, stream: bool) -> tuple[str, str]:
        attempted_providers.append("remote")
        raise AssertionError("remote provider must not be attempted")

    monkeypatch.setenv("LLM_FALLBACK_ORDER", "openai_compat,ollama")
    monkeypatch.setattr(LLMClient, "_call_fake", fail_fake)
    monkeypatch.setattr(LLMClient, "_call_openai_compat", record_remote)
    monkeypatch.setattr(LLMClient, "_call_ollama", record_remote)

    service, pipeline = _service(
        {"squad-a": {"permanent_agent_ids": ["tech-lead"], "agent_settings": []}}
    )
    result = service.process(
        _request("squad-a", "message-provider-fail", "@tech-lead inspect the production 502")
    )

    assert result.error_code == "pipeline_error"
    assert pipeline.pipeline.llm_client.fallback_order == ("fake",)
    assert attempted_providers == []


def test_request_rejects_frontend_supplied_agent_configuration() -> None:
    with pytest.raises(ValidationError):
        ChatProcessingRequest(
            squad_id="squad-a",
            message_id="message-a",
            sender_id="local-user",
            text="check this",
            agents=[{"id": "tech-lead"}],
        )


def test_proactive_chattiness_is_rejected_until_pipeline_semantics_exist() -> None:
    service, pipeline = _service(
        {
            "squad-a": {
                "permanent_agent_ids": ["tech-lead"],
                "agent_settings": [
                    {"agent_id": "tech-lead", "enabled": True, "chattiness": "proactive"}
                ],
            }
        }
    )

    result = service.process(_request("squad-a", "message-config", "check this"))

    assert result.processing_status == "failed"
    assert result.error_code == "unsupported_group_configuration"
    assert pipeline.calls == []


def test_malformed_chattiness_returns_stable_configuration_error() -> None:
    service, pipeline = _service(
        {
            "squad-a": {
                "permanent_agent_ids": ["tech-lead"],
                "agent_settings": [
                    {"agent_id": "tech-lead", "enabled": True, "chattiness": []}
                ],
            }
        }
    )

    result = service.process(_request("squad-a", "message-config-invalid", "check this"))

    assert result.processing_status == "failed"
    assert result.error_code == "invalid_group_configuration"
    assert pipeline.calls == []
