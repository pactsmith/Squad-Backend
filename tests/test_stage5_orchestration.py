from __future__ import annotations

import asyncio
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping, Sequence

import pytest

AGENT_WORKFLOW_DIR = Path(__file__).resolve().parents[1] / "Agent_WorkFlow"
if str(AGENT_WORKFLOW_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_WORKFLOW_DIR))

from app.schemas.chat_processing import ChatProcessingRequest
from app.services.chat_processing_service import (
    ChatProcessingService,
    build_default_chat_processing_service,
)
from llm.client import LLMClient, ProviderTimeoutError
from main import AgentServicePipeline
from orchestrator.embeddings import FakeEmbedder
from squad_loader import load_io
import worker as local_worker_mod

_DEFAULT_SETTINGS = load_io("local_source").default_settings


class _GroupRepo:
    def __init__(self, groups: Mapping[str, Mapping[str, Any]]) -> None:
        self.groups = groups

    def get_group_config(self, squad_id: str) -> Mapping[str, Any] | None:
        cfg = self.groups.get(squad_id)
        return deepcopy(cfg) if cfg is not None else None


class _ContextRepo:
    def __init__(self, context: Mapping[str, Any] | None = None) -> None:
        self._context = context or {}

    def get_context(
        self,
        *,
        squad_id: str,
        message_id: str,
        reply_to_message_id: str | None,
    ) -> Mapping[str, Any]:
        return deepcopy(self._context)


class _SpyLLMClient(LLMClient):
    def __init__(
        self,
        *,
        fail_on_call_index: int | None = None,
        fail_exc: BaseException | None = None,
    ) -> None:
        super().__init__(provider="fake", fallback_order=("fake",))
        self.recorded_calls: list[dict[str, Any]] = []
        self.fail_on_call_index = fail_on_call_index
        self.fail_exc = fail_exc

    def generate(
        self,
        system: str,
        messages: Sequence[Mapping[str, str]],
        stream: bool = True,
    ) -> str:
        idx = len(self.recorded_calls)
        self.recorded_calls.append({"system": system, "messages": deepcopy(list(messages)), "stream": stream})
        if self.fail_on_call_index is not None and idx == self.fail_on_call_index and self.fail_exc is not None:
            raise self.fail_exc
        return super().generate(system, messages, stream=stream)


def _req(squad_id: str, message_id: str, text: str) -> ChatProcessingRequest:
    return ChatProcessingRequest(
        squad_id=squad_id,
        message_id=message_id,
        sender_id="user-a",
        sender_name="Alice",
        role_title="Squad Owner",
        text=text,
    )


def test_empty_pool_produces_zero_llm_calls_and_silence() -> None:
    spy_llm = _SpyLLMClient()
    pipeline = AgentServicePipeline(embedder=FakeEmbedder(), llm_client=spy_llm)
    service = ChatProcessingService(
        group_config_repository=_GroupRepo({"sq-empty": {"permanent_agent_ids": [], "agent_settings": []}}),
        conversation_context_repository=_ContextRepo(),
        pipeline=pipeline,
        default_pipeline_settings=_DEFAULT_SETTINGS(),
    )

    res = service.process(_req("sq-empty", "m-empty", "@tech-lead please check 502"))
    assert res.processing_status == "completed"
    assert res.silenced is True
    assert res.replies == []
    assert spy_llm.recorded_calls == []


def test_multi_agent_deterministic_order_context_isolation_and_replies() -> None:
    spy_llm = _SpyLLMClient()
    pipeline = AgentServicePipeline(embedder=FakeEmbedder(), llm_client=spy_llm)
    recent_ctx = {
        "recent": [
            {
                "id": "m-prev-1",
                "squad_id": "sq-multi",
                "sender_id": "user-b",
                "sender_name": "Bob",
                "text": "Auth gateway returned 502 in staging",
                "created_at": "2026-11-27T00:00:00+00:00",
                "is_agent": False,
                "agent_id": None,
                "role_title": "Member",
            }
        ]
    }
    service = ChatProcessingService(
        group_config_repository=_GroupRepo(
            {"sq-multi": {"permanent_agent_ids": ["tech-lead", "qa-agent"], "agent_settings": []}}
        ),
        conversation_context_repository=_ContextRepo(recent_ctx),
        pipeline=pipeline,
        default_pipeline_settings=_DEFAULT_SETTINGS(),
    )

    res1 = service.process(_req("sq-multi", "m-multi-1", "@tech-lead @qa-agent inspect the 502"))
    assert res1.processing_status == "completed"
    assert res1.routing_status == "routed"
    assert [r.agent_id for r in res1.replies] == ["tech-lead", "qa-agent"]
    assert [r.client_message_id for r in res1.replies] == [
        "agent-tech-lead-m-multi-1",
        "agent-qa-agent-m-multi-1",
    ]
    assert len(spy_llm.recorded_calls) == 2
    # Both agents receive the prior history + trigger, and Agent 1's reply is not injected into Agent 2's recent
    for call in spy_llm.recorded_calls:
        contents = [m["content"] for m in call["messages"]]
        assert any("Auth gateway returned 502" in c for c in contents)
        assert any("@tech-lead @qa-agent inspect the 502" in c for c in contents)
        assert len(contents) == 2

    # Cross-squad history leakage is rejected fail-closed
    bad_service = ChatProcessingService(
        group_config_repository=_GroupRepo({"sq-multi": {"permanent_agent_ids": ["tech-lead"]}}),
        conversation_context_repository=_ContextRepo(
            {
                "recent": [
                    {
                        "id": "m-other-squad",
                        "squad_id": "sq-other",
                        "sender_id": "user-c",
                        "sender_name": "Eve",
                        "text": "Secret from another squad",
                        "created_at": "2026-11-27T00:00:00+00:00",
                    }
                ]
            }
        ),
        pipeline=AgentServicePipeline(embedder=FakeEmbedder(), llm_client=_SpyLLMClient()),
        default_pipeline_settings=_DEFAULT_SETTINGS(),
    )
    bad_res = bad_service.process(_req("sq-multi", "m-leak", "@tech-lead hello"))
    assert bad_res.processing_status == "failed"
    assert bad_res.error_code == "invalid_conversation_context"


def test_partial_agent_timeout_fails_cleanly_and_cancellation_propagates() -> None:
    # Second agent times out -> controlled pipeline_error, no partial corrupted replies
    spy_timeout = _SpyLLMClient(
        fail_on_call_index=1,
        fail_exc=ProviderTimeoutError("simulated timeout on second agent"),
    )
    service_to = ChatProcessingService(
        group_config_repository=_GroupRepo({"sq-1": {"permanent_agent_ids": ["tech-lead", "qa-agent"]}}),
        conversation_context_repository=_ContextRepo(),
        pipeline=AgentServicePipeline(embedder=FakeEmbedder(), llm_client=spy_timeout),
        default_pipeline_settings=_DEFAULT_SETTINGS(),
    )
    res_to = service_to.process(_req("sq-1", "m-to-1", "@tech-lead @qa-agent check 502"))
    assert res_to.processing_status == "failed"
    assert res_to.error_code == "pipeline_error"
    assert res_to.replies == []

    # asyncio.CancelledError is BaseException and must propagate (never swallowed)
    spy_cancel = _SpyLLMClient(
        fail_on_call_index=0,
        fail_exc=asyncio.CancelledError(),
    )
    service_cancel = ChatProcessingService(
        group_config_repository=_GroupRepo({"sq-1": {"permanent_agent_ids": ["tech-lead"]}}),
        conversation_context_repository=_ContextRepo(),
        pipeline=AgentServicePipeline(embedder=FakeEmbedder(), llm_client=spy_cancel),
        default_pipeline_settings=_DEFAULT_SETTINGS(),
    )
    with pytest.raises(asyncio.CancelledError):
        service_cancel.process(_req("sq-1", "m-cancel-1", "@tech-lead check 502"))


def test_defaults_remain_pinned_to_fake_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    worker = local_worker_mod.build_local_worker()
    assert worker.pipeline.llm_client.fallback_order == ("fake",)

    default_svc = build_default_chat_processing_service(
        squads_repository=object(),
        messages_repository=object(),
    )
    assert default_svc.pipeline.llm_client.fallback_order == ("fake",)
