from __future__ import annotations

import logging
import sys
from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from pydantic import ValidationError

from app.schemas.chat_processing import (
    ChatProcessingReply,
    ChatProcessingRequest,
    ChatProcessingResult,
    ResolvedConversationContext,
)

logger = logging.getLogger(__name__)

_PIPELINE_SETTING_KEYS = {
    "silence_by_default",
    "max_agent_depth",
    "wait_before_speaking_sec",
    "quiet_hours",
    "allow_member_agent_invoking",
    "max_replies_per_turn",
    "language_hint",
}
_AGENT_SETTING_KEYS = {
    "agent_id",
    "enabled",
    "chattiness",
    "wait_before_speaking_sec",
    "max_msgs_per_10min",
    "cooldown_sec",
    "squad_id",
    "updated_at",
    "updated_by",
}
_PIPELINE_AGENT_OVERRIDES = {
    "wait_before_speaking_sec",
    "max_msgs_per_10min",
    "cooldown_sec",
}


class GroupConfigurationRepository(Protocol):
    def get_group_config(self, squad_id: str) -> Mapping[str, Any] | None:
        """Return trusted group configuration, or None when the group is absent."""


class ConversationContextRepository(Protocol):
    def get_context(
        self,
        *,
        squad_id: str,
        message_id: str,
        reply_to_message_id: str | None,
    ) -> Mapping[str, Any] | None:
        """Return same-squad history and reply target, excluding the incoming message."""


class AgentPipeline(Protocol):
    agents: Mapping[str, Any]

    def process_turn(
        self,
        payload: dict[str, Any],
        *,
        now: float | None = None,
        write_to_io: bool = False,
    ) -> dict[str, Any]: ...


class GroupConfigurationError(ValueError):
    error_code = "invalid_group_configuration"


class UnsupportedAgentConfigurationError(GroupConfigurationError):
    error_code = "unsupported_agent_configuration"


class UnsupportedGroupSettingError(GroupConfigurationError):
    error_code = "unsupported_group_configuration"


class PipelineResultError(ValueError):
    pass


class ConversationContextError(ValueError):
    pass


class GroupAgentConfigResolver:
    """Adapt trusted group settings to the existing pipeline input contract."""

    def __init__(
        self,
        *,
        supported_agents: Mapping[str, Any],
        default_pipeline_settings: Mapping[str, Any],
    ) -> None:
        self.supported_agents = supported_agents
        self.default_pipeline_settings = deepcopy(dict(default_pipeline_settings))

    def resolve(self, group_config: Mapping[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        raw_agent_ids = group_config.get(
            "permanent_agent_ids",
            group_config.get("permanentAgentIds", []),
        )
        if raw_agent_ids is None:
            raw_agent_ids = []
        if not isinstance(raw_agent_ids, (list, tuple)):
            raise GroupConfigurationError("permanent_agent_ids must be a list")
        if any(not isinstance(agent_id, str) or not agent_id.strip() for agent_id in raw_agent_ids):
            raise GroupConfigurationError("permanent_agent_ids contains an invalid entry")
        if len(set(raw_agent_ids)) != len(raw_agent_ids):
            raise GroupConfigurationError("permanent_agent_ids contains duplicates")

        unsupported_ids = sorted(set(raw_agent_ids) - set(self.supported_agents))
        if unsupported_ids:
            raise UnsupportedAgentConfigurationError("group has unsupported agent IDs")

        settings_rows = group_config.get("agent_settings", [])
        if settings_rows is None:
            settings_rows = []
        if not isinstance(settings_rows, (list, tuple)):
            raise GroupConfigurationError("agent_settings must be a list")

        settings_by_agent: dict[str, Mapping[str, Any]] = {}
        for row in settings_rows:
            if not isinstance(row, Mapping):
                raise GroupConfigurationError("agent_settings contains an invalid row")
            unknown_fields = set(row) - _AGENT_SETTING_KEYS
            if unknown_fields:
                raise GroupConfigurationError("agent_settings contains unsupported fields")
            agent_id = row.get("agent_id")
            if not isinstance(agent_id, str) or not agent_id:
                raise GroupConfigurationError("agent_settings row is missing agent_id")
            if agent_id not in self.supported_agents:
                raise UnsupportedAgentConfigurationError("agent_settings contains an unsupported agent ID")
            if agent_id in settings_by_agent:
                raise GroupConfigurationError("agent_settings contains duplicate rows")
            settings_by_agent[agent_id] = row

        agents: list[dict[str, Any]] = []
        for agent_id in raw_agent_ids:
            runtime_agent = self.supported_agents[agent_id]
            profile = getattr(runtime_agent, "profile", None)
            if not isinstance(profile, Mapping):
                raise GroupConfigurationError("pipeline agent has no supported profile")

            agent_config = deepcopy(dict(profile))
            agent_config["id"] = agent_id
            override = settings_by_agent.get(agent_id, {})

            enabled = override.get("enabled", agent_config.get("enabled", True))
            if not isinstance(enabled, bool):
                raise GroupConfigurationError("agent enabled setting must be boolean")
            chattiness = override.get("chattiness", "balanced")
            if not isinstance(chattiness, str) or chattiness not in {"silent", "balanced", "proactive"}:
                raise GroupConfigurationError("agent chattiness setting is invalid")
            if chattiness == "proactive":
                raise UnsupportedGroupSettingError(
                    "the existing pipeline has no defined proactive chattiness mapping"
                )
            if not enabled or chattiness == "silent":
                continue

            for key in _PIPELINE_AGENT_OVERRIDES:
                if key not in override:
                    continue
                value = override[key]
                if key == "max_msgs_per_10min":
                    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                        raise GroupConfigurationError(f"{key} must be a non-negative integer")
                elif isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                    raise GroupConfigurationError(f"{key} must be a non-negative number")
                agent_config[key] = value
            agents.append(agent_config)

        pipeline_settings = deepcopy(self.default_pipeline_settings)
        raw_pipeline_settings = group_config.get("pipeline_settings", {})
        if not isinstance(raw_pipeline_settings, Mapping):
            raise GroupConfigurationError("pipeline_settings must be an object")
        unknown_settings = set(raw_pipeline_settings) - _PIPELINE_SETTING_KEYS
        if unknown_settings:
            raise GroupConfigurationError("pipeline_settings contains unsupported fields")
        pipeline_settings.update(raw_pipeline_settings)

        governance = group_config.get("governance", {})
        if governance is not None and not isinstance(governance, Mapping):
            raise GroupConfigurationError("governance must be an object")
        if governance and "allowMemberAgentInvoking" in governance:
            allow_invoke = governance["allowMemberAgentInvoking"]
            if not isinstance(allow_invoke, bool):
                raise GroupConfigurationError("allowMemberAgentInvoking must be boolean")
            pipeline_settings["allow_member_agent_invoking"] = allow_invoke

        return agents, pipeline_settings


class ChatProcessingService:
    """Run one validated message through the shared AgentServicePipeline."""

    def __init__(
        self,
        *,
        group_config_repository: GroupConfigurationRepository,
        conversation_context_repository: ConversationContextRepository,
        pipeline: AgentPipeline,
        default_pipeline_settings: Mapping[str, Any],
    ) -> None:
        self.group_config_repository = group_config_repository
        self.conversation_context_repository = conversation_context_repository
        self.pipeline = pipeline
        self.config_resolver = GroupAgentConfigResolver(
            supported_agents=pipeline.agents,
            default_pipeline_settings=default_pipeline_settings,
        )

    def process(self, request: ChatProcessingRequest) -> ChatProcessingResult:
        try:
            group_config = self.group_config_repository.get_group_config(request.squad_id)
        except Exception as exc:
            logger.warning(
                "chat_processing group config lookup failed squad_id=%s error_type=%s",
                request.squad_id,
                type(exc).__name__,
            )
            return self._failed(request, "group_configuration_error")

        if group_config is None:
            return self._failed(request, "group_not_found")
        if not isinstance(group_config, Mapping):
            return self._failed(request, "invalid_group_configuration")

        try:
            agents, settings = self.config_resolver.resolve(group_config)
        except UnsupportedAgentConfigurationError:
            return self._failed(request, "unsupported_agent_configuration")
        except UnsupportedGroupSettingError:
            return self._failed(request, "unsupported_group_configuration")
        except GroupConfigurationError:
            return self._failed(request, "invalid_group_configuration")

        try:
            raw_context = self.conversation_context_repository.get_context(
                squad_id=request.squad_id,
                message_id=request.message_id,
                reply_to_message_id=request.reply_to_message_id,
            )
            context = self._normalize_context(request, raw_context)
        except ValidationError:
            return self._failed(request, "invalid_conversation_context")
        except ConversationContextError:
            return self._failed(request, "invalid_conversation_context")
        except Exception as exc:
            logger.warning(
                "chat_processing context lookup failed squad_id=%s message_id=%s error_type=%s",
                request.squad_id,
                request.message_id,
                type(exc).__name__,
            )
            return self._failed(request, "conversation_context_error")

        payload = self._pipeline_payload(request, context, agents, settings)
        try:
            pipeline_result = self.pipeline.process_turn(payload, write_to_io=False)
        except Exception as exc:
            logger.warning(
                "chat_processing pipeline failed squad_id=%s message_id=%s error_type=%s",
                request.squad_id,
                request.message_id,
                type(exc).__name__,
            )
            return self._failed(request, "pipeline_error")

        try:
            return self._normalize_result(request, pipeline_result)
        except PipelineResultError:
            return self._failed(request, "invalid_pipeline_result")
        except ValidationError:
            return self._failed(request, "invalid_pipeline_result")

    @staticmethod
    def _normalize_context(
        request: ChatProcessingRequest,
        raw_context: Mapping[str, Any] | None,
    ) -> ResolvedConversationContext:
        if raw_context is None:
            raw_context = {}
        if not isinstance(raw_context, Mapping):
            raise ConversationContextError("conversation context must be an object")

        context = ResolvedConversationContext.model_validate(raw_context)
        if any(
            item.squad_id != request.squad_id or item.id == request.message_id
            for item in context.recent
        ):
            raise ConversationContextError("conversation history is outside the request scope")

        if context.reply_to is not None:
            if (
                context.reply_to.squad_id != request.squad_id
                or context.reply_to.id != request.reply_to_message_id
            ):
                raise ConversationContextError("reply target does not match the request")
        elif request.reply_to_message_id is not None:
            raise ConversationContextError("reply target was not resolved")

        return context

    @staticmethod
    def _pipeline_payload(
        request: ChatProcessingRequest,
        context: ResolvedConversationContext,
        agents: list[dict[str, Any]],
        settings: dict[str, Any],
    ) -> dict[str, Any]:
        message = {
            "id": request.message_id,
            "squad_id": request.squad_id,
            "sender_id": request.sender_id,
            "sender_name": request.sender_name,
            "role_title": request.role_title,
            "text": request.text,
            "type": "message",
            "is_agent": False,
            "agent_id": None,
            "depth": 0,
            "created_at": request.created_at.isoformat(),
        }
        if context.reply_to is not None:
            message["reply_to"] = context.reply_to.to_pipeline_dict()
        recent = []
        for item in context.recent:
            recent_item = item.model_dump(mode="json", exclude={"reply_to"})
            if item.reply_to is not None:
                recent_item["reply_to"] = item.reply_to.to_pipeline_dict()
            recent.append(recent_item)
        return {
            "squad_id": request.squad_id,
            "message": message,
            "recent": recent,
            "agents": agents,
            "settings": settings,
        }

    @staticmethod
    def _normalize_result(
        request: ChatProcessingRequest,
        pipeline_result: Mapping[str, Any],
    ) -> ChatProcessingResult:
        if not isinstance(pipeline_result, Mapping):
            raise PipelineResultError("pipeline result must be an object")
        required_fields = {"squad_id", "message_id", "decisions", "replies"}
        if not required_fields.issubset(pipeline_result):
            raise PipelineResultError("pipeline result is missing required fields")
        if (
            pipeline_result.get("squad_id") != request.squad_id
            or pipeline_result.get("message_id") != request.message_id
        ):
            raise PipelineResultError("pipeline result correlation does not match request")

        decisions = pipeline_result.get("decisions", [])
        raw_replies = pipeline_result.get("replies", [])
        if not isinstance(decisions, Sequence) or isinstance(decisions, (str, bytes)):
            raise PipelineResultError("pipeline decisions must be a list")
        if not isinstance(raw_replies, Sequence) or isinstance(raw_replies, (str, bytes)):
            raise PipelineResultError("pipeline replies must be a list")
        if "silenced" in pipeline_result and not isinstance(pipeline_result["silenced"], bool):
            raise PipelineResultError("pipeline silenced status must be boolean")

        replies: list[ChatProcessingReply] = []
        for item in raw_replies:
            if not isinstance(item, Mapping):
                raise PipelineResultError("pipeline reply entry must be an object")
            if not {"agent", "mode", "text"}.issubset(item):
                raise PipelineResultError("pipeline reply entry is missing required fields")
            replies.append(
                ChatProcessingReply(
                    agent_id=item["agent"],
                    mode=item["mode"],
                    text=item["text"],
                    reply_to_message_id=item.get("reply_to_message_id"),
                    reaction_emoji=item.get("reaction_emoji"),
                    client_message_id=item.get("client_message_id"),
                )
            )

        selected_ids: list[str] = []
        passed = False
        for decision in decisions:
            if not isinstance(decision, Mapping):
                raise PipelineResultError("pipeline decision entry must be an object")
            if not {"agent", "mode", "reason", "confidence", "urgency"}.issubset(decision):
                raise PipelineResultError("pipeline decision entry is missing required fields")
            agent_id = decision.get("agent")
            was_passed = "agent_passed" in str(decision.get("reason", ""))
            if isinstance(agent_id, str) and (decision.get("mode") != "none" or was_passed):
                if agent_id not in selected_ids:
                    selected_ids.append(agent_id)
            passed = passed or was_passed

        for reply in replies:
            if reply.agent_id not in selected_ids:
                selected_ids.append(reply.agent_id)

        primary = next(
            (item for item in decisions if isinstance(item, Mapping) and item.get("is_lead")),
            next((item for item in decisions if isinstance(item, Mapping)), None),
        )
        classification = primary.get("intent") if primary else None
        if not isinstance(classification, str):
            classification = None

        error_code = None
        if classification == "unsupported_agent":
            routing_status = "unsupported_agent"
            error_code = "unsupported_agent"
        elif classification == "no_executable_agents":
            routing_status = "no_executable_agents"
            error_code = "no_executable_agents"
        elif replies:
            routing_status = "routed"
        elif passed:
            routing_status = "passed"
        else:
            routing_status = "silenced"

        return ChatProcessingResult(
            message_id=request.message_id,
            squad_id=request.squad_id,
            processing_status="completed",
            routing_status=routing_status,
            selected_agent_ids=selected_ids,
            classification=classification,
            replies=replies,
            silenced=not replies,
            error_code=error_code,
        )

    @staticmethod
    def _failed(request: ChatProcessingRequest, error_code: str) -> ChatProcessingResult:
        return ChatProcessingResult(
            message_id=request.message_id,
            squad_id=request.squad_id,
            processing_status="failed",
            routing_status="error",
            silenced=False,
            error_code=error_code,
        )


def _ensure_agent_workflow_on_path() -> Path:
    workflow_dir = Path(__file__).resolve().parents[2] / "Agent_WorkFlow"
    if str(workflow_dir) not in sys.path:
        sys.path.insert(0, str(workflow_dir))
    return workflow_dir


class RepositoryGroupConfigAdapter:
    """Resolve trusted squad configuration and optional agent settings from repositories."""

    def __init__(self, squads_repository: Any) -> None:
        self.squads_repository = squads_repository

    def get_group_config(self, squad_id: str) -> Mapping[str, Any] | None:
        squad = self.squads_repository.get_by_id(squad_id)
        if squad is None:
            return None

        agent_settings: list[dict[str, Any]] = []
        client = getattr(self.squads_repository, "client", None)
        if client is not None:
            try:
                res = (
                    client.from_("squad_agent_settings")
                    .select("squad_id, agent_id, enabled, chattiness, wait_before_speaking_sec, max_msgs_per_10min, cooldown_sec, updated_at, updated_by")
                    .eq("squad_id", squad_id)
                    .execute()
                )
                if isinstance(res.data, list):
                    agent_settings = res.data
            except Exception:
                agent_settings = []

        return {
            "permanent_agent_ids": squad.get("permanent_agent_ids"),
            "governance": squad.get("governance") or {},
            "agent_settings": agent_settings,
        }


class RepositoryConversationContextAdapter:
    """Load bounded, squad-scoped conversation history and reply target from MessagesRepository."""

    def __init__(self, messages_repository: Any, *, recent_limit: int = 25) -> None:
        self.messages_repository = messages_repository
        self.recent_limit = recent_limit

    @staticmethod
    def _coerce_timestamp(value: Any) -> str:
        if isinstance(value, datetime):
            dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
            return dt.isoformat()
        if isinstance(value, str) and value.strip():
            raw = value.strip()
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.isoformat()
            except ValueError:
                pass
        return datetime.now(timezone.utc).isoformat()

    def get_context(
        self,
        *,
        squad_id: str,
        message_id: str,
        reply_to_message_id: str | None,
    ) -> Mapping[str, Any]:
        rows = self.messages_repository.fetch_messages(squad_id=squad_id, limit=self.recent_limit)
        recent: list[dict[str, Any]] = []
        for row in rows or []:
            row_id = row.get("id")
            if not row_id or row_id == message_id:
                continue
            recent.append(
                {
                    "id": str(row_id),
                    "squad_id": str(row.get("squad_id") or squad_id),
                    "sender_id": str(row.get("sender_id") or "member"),
                    "sender_name": str(row.get("sender_name") or "Member"),
                    "text": str(row.get("text") or row.get("content") or ""),
                    "created_at": self._coerce_timestamp(row.get("created_at")),
                    "is_agent": bool(row.get("is_agent", False)),
                    "agent_id": row.get("agent_id"),
                    "role_title": str(row.get("role_title") or "Member"),
                }
            )

        reply_to: dict[str, Any] | None = None
        if reply_to_message_id:
            target = self.messages_repository.get_by_id(reply_to_message_id)
            if target is not None and target.get("squad_id") == squad_id:
                reply_to = {
                    "id": str(target["id"]),
                    "squad_id": str(target["squad_id"]),
                    "sender_id": target.get("sender_id"),
                    "sender_name": target.get("sender_name"),
                    "is_agent": bool(target.get("is_agent", False)),
                    "agent_id": target.get("agent_id"),
                    "text": target.get("text") or target.get("content"),
                }

        return {"recent": recent, "reply_to": reply_to}


def make_deterministic_agent_reply_id(agent_id: str, trigger_message_id: str) -> str:
    _ensure_agent_workflow_on_path()
    from squad_loader import load_io

    writer_mod = load_io("supabase_writer")
    return writer_mod.make_deterministic_message_id(agent_id, trigger_message_id)


def build_default_chat_processing_service(
    *,
    squads_repository: Any | None = None,
    messages_repository: Any | None = None,
    llm_client: Any | None = None,
    embedder: Any | None = None,
    shadow_logger: Any | None = None,
) -> ChatProcessingService:
    """Construct ChatProcessingService wired to repositories, environment-driven embedder, LLMClient, and ShadowLogger."""
    _ensure_agent_workflow_on_path()
    import os
    from llm.client import LLMClient
    from main import AgentServicePipeline
    from orchestrator.embeddings import get_embedder
    from squad_loader import load_io, load_logging

    ShadowLogger = load_logging("shadow_log").ShadowLogger

    if squads_repository is None:
        from app.db.repositories.squads_repo import squads_repo

        squads_repository = squads_repo
    if messages_repository is None:
        from app.db.repositories.messages_repo import messages_repo

        messages_repository = messages_repo

    if embedder is None:
        backend_choice = os.getenv("EMBEDDER_BACKEND", "auto").strip().lower()
        embedder = get_embedder(backend=backend_choice)

    if llm_client is None:
        provider = os.getenv("LLM_PROVIDER", "").strip().lower() or None
        fallback_raw = os.getenv("LLM_FALLBACK_ORDER", "").strip() or None
        fallback_tuple = tuple(p.strip().lower() for p in fallback_raw.split(",") if p.strip()) if fallback_raw else None
        llm_client = LLMClient(provider=provider, fallback_order=fallback_tuple)

    if shadow_logger is None:
        shadow_logger = ShadowLogger()

    default_settings = load_io("local_source").default_settings()
    pipeline = AgentServicePipeline(
        embedder=embedder,
        llm_client=llm_client,
        shadow_logger=shadow_logger,
    )
    return ChatProcessingService(
        group_config_repository=RepositoryGroupConfigAdapter(squads_repository),
        conversation_context_repository=RepositoryConversationContextAdapter(messages_repository),
        pipeline=pipeline,
        default_pipeline_settings=default_settings,
    )
