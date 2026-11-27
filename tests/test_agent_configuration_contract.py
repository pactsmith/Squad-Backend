from __future__ import annotations

import sys
import types
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping

import pytest
from pydantic import ValidationError

AGENT_WORKFLOW_DIR = Path(__file__).resolve().parents[1] / "Agent_WorkFlow"
if str(AGENT_WORKFLOW_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_WORKFLOW_DIR))

try:
    from app.db.repositories.squads_repo import SquadsRepository
except ModuleNotFoundError:
    import importlib.util

    fake_session = types.ModuleType("app.db.session")
    fake_session.supabase_client = None
    sys.modules.setdefault("app.db.session", fake_session)

    repo_path = Path(__file__).resolve().parents[1] / "app" / "db" / "repositories" / "squads_repo.py"
    spec = importlib.util.spec_from_file_location("squads_repo_isolated", repo_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    SquadsRepository = module.SquadsRepository

from app.schemas.chat_processing import ChatProcessingRequest
from app.schemas.squad import SquadCreate
from app.services.chat_processing_service import (
    ChatProcessingService,
    GroupAgentConfigResolver,
    RepositoryConversationContextAdapter,
    RepositoryGroupConfigAdapter,
    UnsupportedAgentConfigurationError,
    UnsupportedGroupSettingError,
)
from llm.client import LLMClient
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
    def get_context(
        self,
        *,
        squad_id: str,
        message_id: str,
        reply_to_message_id: str | None,
    ) -> Mapping[str, Any] | None:
        return {}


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


def _pipeline() -> AgentServicePipeline:
    return AgentServicePipeline(
        embedder=FakeEmbedder(),
        llm_client=LLMClient(provider="fake", fallback_order=("fake",)),
    )


def _service(
    groups: Mapping[str, Mapping[str, Any]],
) -> tuple[ChatProcessingService, RecordingPipeline]:
    pipeline = RecordingPipeline(_pipeline().agents)
    service = ChatProcessingService(
        group_config_repository=FixtureGroupConfigRepository(groups),
        conversation_context_repository=FixtureConversationContextRepository(),
        pipeline=pipeline,
        default_pipeline_settings=default_pipeline_settings(),
    )
    return service, pipeline


def _request(squad_id: str, message_id: str, text: str = "please check this") -> ChatProcessingRequest:
    return ChatProcessingRequest(
        squad_id=squad_id,
        message_id=message_id,
        sender_id="local-user",
        sender_name="Local User",
        text=text,
    )


@pytest.mark.parametrize("agent_id", ["tech-lead", "qa-agent", "product-mgr"])
def test_each_supported_pipeline_agent_id_resolves_cleanly(agent_id: str) -> None:
    service, pipeline = _service(
        {"squad-a": {"permanent_agent_ids": [agent_id], "agent_settings": []}}
    )

    result = service.process(_request("squad-a", f"msg-{agent_id}"))

    assert result.processing_status == "completed"
    assert len(pipeline.calls) == 1
    assert [a["id"] for a in pipeline.calls[0]["agents"]] == [agent_id]


@pytest.mark.parametrize(
    "template_id",
    [
        "backend-eng",
        "security-agent",
        "database-arch",
        "workspace-router",
        "frontend-eng",
        "unknown-agent",
    ],
)
def test_non_pipeline_and_frontend_template_ids_are_rejected_without_aliasing(
    template_id: str,
) -> None:
    service, pipeline = _service(
        {"squad-bad": {"permanent_agent_ids": [template_id], "agent_settings": []}}
    )

    result = service.process(_request("squad-bad", f"msg-{template_id}"))

    assert result.processing_status == "failed"
    assert result.error_code == "unsupported_agent_configuration"
    assert pipeline.calls == []


@pytest.mark.parametrize(
    "mixed_pool",
    [
        ["tech-lead", "security-agent"],
        ["qa-agent", "backend-eng"],
        ["product-mgr", "database-arch"],
        ["tech-lead", "qa-agent", "workspace-router"],
    ],
)
def test_mixed_valid_and_invalid_agent_pool_is_rejected_as_a_whole(
    mixed_pool: list[str],
) -> None:
    service, pipeline = _service(
        {"squad-mixed": {"permanent_agent_ids": mixed_pool, "agent_settings": []}}
    )

    result = service.process(_request("squad-mixed", "msg-mixed"))

    assert result.processing_status == "failed"
    assert result.error_code == "unsupported_agent_configuration"
    assert pipeline.calls == []


def test_unsupported_agent_id_in_agent_settings_is_rejected() -> None:
    service, pipeline = _service(
        {
            "squad-settings-bad": {
                "permanent_agent_ids": ["tech-lead"],
                "agent_settings": [
                    {"agent_id": "security-agent", "enabled": True, "chattiness": "balanced"}
                ],
            }
        }
    )

    result = service.process(_request("squad-settings-bad", "msg-settings-bad"))

    assert result.processing_status == "failed"
    assert result.error_code == "unsupported_agent_configuration"
    assert pipeline.calls == []


@pytest.mark.parametrize(
    "group_config",
    [
        {},
        {"permanent_agent_ids": None},
        {"permanent_agent_ids": []},
        {"permanentAgentIds": []},
    ],
)
def test_omitted_or_empty_agent_list_resolves_to_explicit_silence_with_no_invented_defaults(
    group_config: dict[str, Any],
) -> None:
    service, pipeline = _service({"squad-empty": group_config})

    result = service.process(_request("squad-empty", "msg-empty"))

    assert result.processing_status == "completed"
    assert result.routing_status == "silenced"
    assert result.silenced is True
    assert result.selected_agent_ids == []
    assert len(pipeline.calls) == 1
    assert pipeline.calls[0]["agents"] == []


def test_proactive_chattiness_is_rejected_while_silent_and_balanced_are_supported() -> None:
    resolver = GroupAgentConfigResolver(
        supported_agents=_pipeline().agents,
        default_pipeline_settings=default_pipeline_settings(),
    )

    with pytest.raises(UnsupportedGroupSettingError):
        resolver.resolve(
            {
                "permanent_agent_ids": ["tech-lead"],
                "agent_settings": [
                    {"agent_id": "tech-lead", "enabled": True, "chattiness": "proactive"}
                ],
            }
        )

    agents, _ = resolver.resolve(
        {
            "permanent_agent_ids": ["tech-lead", "qa-agent"],
            "agent_settings": [
                {"agent_id": "tech-lead", "enabled": True, "chattiness": "silent"},
                {"agent_id": "qa-agent", "enabled": True, "chattiness": "balanced"},
            ],
        }
    )
    assert [a["id"] for a in agents] == ["qa-agent"]


def test_configuration_resolution_is_deterministic_and_non_mutating() -> None:
    resolver = GroupAgentConfigResolver(
        supported_agents=_pipeline().agents,
        default_pipeline_settings=default_pipeline_settings(),
    )
    raw_config = {
        "permanent_agent_ids": ["product-mgr", "tech-lead"],
        "agent_settings": [
            {
                "agent_id": "tech-lead",
                "enabled": True,
                "chattiness": "balanced",
                "cooldown_sec": 15,
            }
        ],
        "pipeline_settings": {"wait_before_speaking_sec": 4},
        "governance": {"allowMemberAgentInvoking": False},
    }
    snapshot = deepcopy(raw_config)

    first_agents, first_settings = resolver.resolve(raw_config)
    second_agents, second_settings = resolver.resolve(raw_config)

    assert raw_config == snapshot
    assert first_agents == second_agents
    assert first_settings == second_settings
    assert [a["id"] for a in first_agents] == ["product-mgr", "tech-lead"]
    assert first_settings["wait_before_speaking_sec"] == 4
    assert first_settings["allow_member_agent_invoking"] is False


def test_resolver_never_aliases_backend_eng_directly() -> None:
    resolver = GroupAgentConfigResolver(
        supported_agents=_pipeline().agents,
        default_pipeline_settings=default_pipeline_settings(),
    )
    with pytest.raises(UnsupportedAgentConfigurationError):
        resolver.resolve({"permanent_agent_ids": ["backend-eng"]})


def test_enabled_false_omits_agent_while_balanced_remains_active() -> None:
    resolver = GroupAgentConfigResolver(
        supported_agents=_pipeline().agents,
        default_pipeline_settings=default_pipeline_settings(),
    )
    agents, _ = resolver.resolve(
        {
            "permanent_agent_ids": ["tech-lead", "qa-agent"],
            "agent_settings": [
                {"agent_id": "tech-lead", "enabled": False, "chattiness": "balanced"},
                {"agent_id": "qa-agent", "enabled": True, "chattiness": "balanced"},
            ],
        }
    )
    assert [a["id"] for a in agents] == ["qa-agent"]


class _FakeQueryResult:
    def __init__(self, data: Any) -> None:
        self.data = data


class _FakeSquadsTable:
    def __init__(self, store: dict[str, list[dict[str, Any]]], table_name: str) -> None:
        self.store = store
        self.table_name = table_name
        self._op: str | None = None
        self._payload: Any = None
        self._filters: list[tuple[str, str, Any]] = []

    def insert(self, payload: dict[str, Any]) -> _FakeSquadsTable:
        self._op = "insert"
        self._payload = deepcopy(payload)
        return self

    def upsert(self, payload: dict[str, Any]) -> _FakeSquadsTable:
        self._op = "upsert"
        self._payload = deepcopy(payload)
        return self

    def select(self, _cols: str = "*") -> _FakeSquadsTable:
        self._op = "select"
        return self

    def eq(self, col: str, val: Any) -> _FakeSquadsTable:
        self._filters.append(("eq", col, val))
        return self

    def in_(self, col: str, vals: list[Any]) -> _FakeSquadsTable:
        self._filters.append(("in", col, set(vals)))
        return self

    def maybe_single(self) -> _FakeSquadsTable:
        self._op = "maybe_single"
        return self

    def execute(self) -> _FakeQueryResult:
        rows = self.store.setdefault(self.table_name, [])
        if self._op == "insert":
            rows.append(deepcopy(self._payload))
            return _FakeQueryResult([deepcopy(self._payload)])
        if self._op == "upsert":
            rows.append(deepcopy(self._payload))
            return _FakeQueryResult([deepcopy(self._payload)])
        matched = []
        for row in rows:
            ok = True
            for kind, col, val in self._filters:
                if kind == "eq" and row.get(col) != val:
                    ok = False
                elif kind == "in" and row.get(col) not in val:
                    ok = False
            if ok:
                matched.append(deepcopy(row))
        if self._op == "maybe_single":
            return _FakeQueryResult(matched[0] if matched else None)
        return _FakeQueryResult(matched)


class _FakeSupabaseClient:
    def __init__(self) -> None:
        self.store: dict[str, list[dict[str, Any]]] = {"squads": [], "squad_members": []}

    def from_(self, table_name: str) -> _FakeSquadsTable:
        return _FakeSquadsTable(self.store, table_name)


def test_squad_create_schema_defaults_and_empty_list_and_rejection() -> None:
    omitted = SquadCreate()
    assert omitted.permanent_agent_ids == ["tech-lead", "qa-agent"]

    explicit_none = SquadCreate(permanent_agent_ids=None)
    assert explicit_none.permanent_agent_ids == ["tech-lead", "qa-agent"]

    explicit_empty = SquadCreate(permanent_agent_ids=[])
    assert explicit_empty.permanent_agent_ids == []

    with pytest.raises(ValidationError):
        SquadCreate(permanent_agent_ids=["backend-eng"])

    with pytest.raises(ValidationError):
        SquadCreate(permanent_agent_ids=["tech-lead", "backend-eng"])

    with pytest.raises(ValidationError):
        SquadCreate(permanent_agent_ids=["security-agent"])


def test_squads_repository_create_and_read_preserve_defaults_and_empty_list() -> None:
    client = _FakeSupabaseClient()
    repo = SquadsRepository(client=client)

    created_default = repo.create({"id": "sq-default", "title": "Default Squad"}, creator_id="user-1")
    assert created_default["permanent_agent_ids"] == ["tech-lead", "qa-agent"]

    created_none = repo.create(
        {"id": "sq-none", "title": "None Squad", "permanent_agent_ids": None},
        creator_id="user-1",
    )
    assert created_none["permanent_agent_ids"] == ["tech-lead", "qa-agent"]

    created_empty = repo.create(
        {"id": "sq-empty", "title": "Empty Squad", "permanent_agent_ids": []},
        creator_id="user-1",
    )
    assert created_empty["permanent_agent_ids"] == []

    fetched_empty = repo.get_by_id("sq-empty")
    assert fetched_empty is not None
    assert fetched_empty["permanent_agent_ids"] == []
    assert fetched_empty["permanentAgentIds"] == []

    listed = repo.list_for_user("user-1")
    empty_row = next(item for item in listed if item["id"] == "sq-empty")
    assert empty_row["permanent_agent_ids"] == []
    assert empty_row["permanentAgentIds"] == []

    with pytest.raises(ValueError):
        repo.create({"id": "sq-bad", "title": "Bad", "permanent_agent_ids": ["backend-eng"]}, creator_id="user-1")

    with pytest.raises(ValueError):
        repo.create({"id": "sq-mixed", "title": "Mixed", "permanent_agent_ids": ["tech-lead", "database-arch"]}, creator_id="user-1")

    service, pipeline = _service({"sq-default": created_default})
    result = service.process(_request("sq-default", "msg-new-default"))
    assert result.processing_status == "completed"
    assert [a["id"] for a in pipeline.calls[0]["agents"]] == ["tech-lead", "qa-agent"]


def test_repository_adapters_invoke_real_fake_provider_pipeline_end_to_end() -> None:
    class _FakeSquadRepo:
        client = None

        def get_by_id(self, squad_id: str) -> dict[str, Any] | None:
            if squad_id == "sq-e2e":
                return {"id": "sq-e2e", "permanent_agent_ids": ["tech-lead", "qa-agent"], "governance": {}}
            return None

    class _FakeMsgRepo:
        def fetch_messages(self, squad_id: str, limit: int = 25) -> list[dict[str, Any]]:
            return []

        def get_by_id(self, message_id: str) -> dict[str, Any] | None:
            return None

    service = ChatProcessingService(
        group_config_repository=RepositoryGroupConfigAdapter(_FakeSquadRepo()),
        conversation_context_repository=RepositoryConversationContextAdapter(_FakeMsgRepo()),
        pipeline=_pipeline(),
        default_pipeline_settings=default_pipeline_settings(),
    )

    result = service.process(
        _request("sq-e2e", "msg-e2e-1", "@tech-lead production 502 on auth gateway")
    )
    assert result.processing_status == "completed"
    assert result.routing_status == "routed"
    assert result.silenced is False
    assert len(result.replies) >= 1
    assert result.replies[0].agent_id == "tech-lead"
    assert result.replies[0].text.strip() != ""
