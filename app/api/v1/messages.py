import os
import uuid
from fastapi import APIRouter, Depends, HTTPException, Query, Body, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from typing import Optional, List, Dict, Any
from app.db.repositories.messages_repo import MessagesRepository, messages_repo
from app.schemas.chat_processing import ChatProcessingRequest
from app.schemas.message import MessageCreate, MessageUpdate, ReactionToggleRequest, MarkReadRequest, DeleteMessageRequest
from app.security.auth import AuthenticatedPrincipal, get_authenticated_principal
from app.security.squad_access import (
    AuthorizedSquadContext,
    SquadAccessDenied,
    SquadAuthorizationUnavailable,
    SquadMembershipAuthorizer,
    get_authorized_squad_context,
    get_squad_membership_authorizer,
)
from app.services.chat_processing_service import (
    ChatProcessingService,
    _ensure_agent_workflow_on_path,
    build_default_chat_processing_service,
    make_deterministic_agent_reply_id,
)

router = APIRouter(tags=["Messages & Chat Operations"])

_ROLE_TITLES = {
    "owner": "Squad Owner",
    "admin": "Squad Admin",
    "member": "Member",
}
_DEFAULT_LEASE_SECONDS = 60
_MAX_WORKFLOW_ATTEMPTS = 5
_CONFIG_ERROR_CODES = {
    "unsupported_agent_configuration",
    "unsupported_group_configuration",
    "invalid_group_configuration",
}
_PERMANENT_ERROR_CODES = {
    "invalid_pipeline_result",
    "invalid_conversation_context",
    "group_not_found",
}


def _classify_workflow_error(error_code: Optional[str]) -> tuple[str, bool]:
    if error_code in _CONFIG_ERROR_CODES:
        return "configuration", False
    if error_code in _PERMANENT_ERROR_CODES:
        return "permanent", False
    return "transient", True


def _public_user_message(user_msg: Dict[str, Any]) -> Dict[str, Any]:
    sanitized = dict(user_msg)
    sanitized.pop("workflow_claim_token", None)
    return sanitized


def _in_flight_response(user_msg: Dict[str, Any]) -> JSONResponse:
    safe_msg = _public_user_message(user_msg)
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=jsonable_encoder(
            {
                "data": safe_msg,
                "user_message": safe_msg,
                "agent_replies": [],
                "processing_status": "processing",
                "routing_status": "in_progress",
                "selected_agent_ids": [],
                "silenced": False,
                "retryable": False,
                "error_class": None,
                "error_code": None,
                "idempotent_replay": True,
            }
        ),
    )


def get_messages_repository() -> MessagesRepository:
    return messages_repo


def get_chat_processing_service() -> ChatProcessingService:
    provider = os.getenv("LLM_PROVIDER", "").strip().lower()
    llm_client = None
    if provider and provider != "fake":
        _ensure_agent_workflow_on_path()
        from llm.client import LLMClient
        llm_client = LLMClient(provider=provider)
    return build_default_chat_processing_service(llm_client=llm_client)

def _resolve_verified_user_id(
    principal: AuthenticatedPrincipal | AuthorizedSquadContext,
    supplied_user_id: Optional[str] = None,
) -> str:
    verified = str(principal.user_id)
    if supplied_user_id is not None and supplied_user_id.strip() and supplied_user_id.strip() != verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "user_identity_mismatch",
                "message": "Authenticated user does not match supplied user_id.",
            },
        )
    return verified


def _authorize_squad(
    principal: AuthenticatedPrincipal,
    squad_id: str,
    authorizer: SquadMembershipAuthorizer,
) -> AuthorizedSquadContext:
    try:
        return authorizer.authorize(principal, squad_id)
    except SquadAccessDenied:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "squad_access_denied",
                "message": "Squad not found or membership is required.",
            },
        ) from None
    except SquadAuthorizationUnavailable:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "squad_authorization_unavailable",
                "message": "Squad access could not be verified right now.",
            },
        ) from None


def _authorize_message_ids(
    principal: AuthenticatedPrincipal,
    message_ids: List[str],
    authorizer: SquadMembershipAuthorizer,
    msg_repo: MessagesRepository,
) -> None:
    checked_squads: set[str] = set()
    for mid in message_ids:
        msg = msg_repo.get_by_id(mid)
        if not msg:
            raise HTTPException(status_code=404, detail="Message not found")
        sq_id = msg.get("squad_id")
        if not sq_id:
            raise HTTPException(status_code=404, detail="Message not found")
        if sq_id not in checked_squads:
            _authorize_squad(principal, sq_id, authorizer)
            checked_squads.add(sq_id)


@router.get("/squads/{squad_id}/messages")
async def get_messages(
    squad_id: str,
    user_id: Optional[str] = Query(None, description="Optional legacy user ID; must match verified token"),
    limit: int = Query(40, ge=1, le=100),
    before_cursor: Optional[str] = Query(None, description="ISO timestamp cursor for backwards pagination"),
    auth_ctx: AuthorizedSquadContext = Depends(get_authorized_squad_context),
    msg_repo: MessagesRepository = Depends(get_messages_repository),
):
    """Fetch cursor-paginated messages for an authorized squad member."""
    verified_user_id = _resolve_verified_user_id(auth_ctx, user_id)
    messages = msg_repo.fetch_messages(
        squad_id=auth_ctx.squad_id,
        user_id=verified_user_id,
        limit=limit,
        before_cursor=before_cursor,
    )
    return {"data": messages}

@router.post("/squads/{squad_id}/messages")
async def send_message(
    squad_id: str,
    req: MessageCreate,
    auth_ctx: AuthorizedSquadContext = Depends(get_authorized_squad_context),
    msg_repo: MessagesRepository = Depends(get_messages_repository),
    processing_service: ChatProcessingService = Depends(get_chat_processing_service),
):
    """Authenticate, durably claim user message, and invoke ChatProcessingService."""
    if req.is_agent or req.sender_type == "agent" or req.agent_id is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "agent_spoofing_rejected",
                "message": "Clients cannot impersonate agents or submit agent messages.",
            },
        )

    msg_type = (req.type or "message").strip() or "message"
    raw_text = req.text if req.text is not None else (req.content or "")
    text_content = raw_text.strip()
    if msg_type == "message" and not text_content:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "empty_message_text",
                "message": "Message text is required.",
            },
        )

    sender_id = str(auth_ctx.user_id)
    role_title = _ROLE_TITLES.get(auth_ctx.role, "Member")
    sender_name = (req.sender_name or "Member").strip() or "Member"
    msg_id = req.id.strip() if isinstance(req.id, str) and req.id.strip() else f"msg-{uuid.uuid4()}"

    reply_to_id: Optional[str] = None
    if isinstance(req.reply_to, dict) and isinstance(req.reply_to.get("id"), str) and req.reply_to["id"].strip():
        reply_to_id = req.reply_to["id"].strip()

    user_payload: Dict[str, Any] = {
        "id": msg_id,
        "squad_id": squad_id,
        "sender_id": sender_id,
        "sender_name": sender_name,
        "role_title": role_title,
        "text": raw_text if msg_type != "message" else text_content,
        "type": msg_type,
        "is_agent": False,
        "agent_id": None,
        "tool_used": None,
        "reactions": {},
        "reply_to": req.reply_to,
        "forwarded": bool(req.forwarded),
    }

    claim_token = str(uuid.uuid4())
    try:
        outcome, raw_user_msg = msg_repo.claim_message_workflow(
            user_payload,
            claim_token=claim_token,
            lease_seconds=_DEFAULT_LEASE_SECONDS,
            max_attempts=_MAX_WORKFLOW_ATTEMPTS,
        )
    except RuntimeError as exc:
        if "SUPABASE_SERVICE_ROLE_KEY" in str(exc):
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "code": "service_role_key_missing",
                    "message": str(exc),
                },
            ) from exc
        raise
    user_msg = _public_user_message(raw_user_msg)

    if outcome == "conflict":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "message_id_conflict",
                "message": "Message ID already belongs to another squad or sender.",
            },
        )
    if outcome == "in_flight":
        return _in_flight_response(user_msg)
    if outcome == "already_completed":
        existing_replies = msg_repo.list_agent_replies_for_trigger(squad_id, msg_id)
        return {
            "data": user_msg,
            "user_message": user_msg,
            "agent_replies": existing_replies,
            "processing_status": "completed",
            "routing_status": "routed" if existing_replies else "silenced",
            "selected_agent_ids": [r.get("agent_id") for r in existing_replies if r.get("agent_id")],
            "silenced": not existing_replies,
            "retryable": False,
            "error_class": None,
            "error_code": None,
            "idempotent_replay": True,
        }
    if outcome == "non_retryable":
        return {
            "data": user_msg,
            "user_message": user_msg,
            "agent_replies": [],
            "processing_status": "failed",
            "routing_status": "error",
            "selected_agent_ids": [],
            "silenced": False,
            "retryable": False,
            "error_class": user_msg.get("workflow_error_class") or "permanent",
            "error_code": user_msg.get("workflow_error_code") or "non_retryable_error",
            "idempotent_replay": True,
        }
    if outcome == "exhausted":
        return {
            "data": user_msg,
            "user_message": user_msg,
            "agent_replies": [],
            "processing_status": "failed",
            "routing_status": "error",
            "selected_agent_ids": [],
            "silenced": False,
            "retryable": False,
            "error_class": "permanent",
            "error_code": "max_workflow_attempts_exceeded",
            "idempotent_replay": True,
        }

    if msg_type != "message":
        return {
            "data": user_msg,
            "user_message": user_msg,
            "agent_replies": [],
            "processing_status": "completed",
            "routing_status": "silenced",
            "selected_agent_ids": [],
            "silenced": True,
            "retryable": False,
            "error_class": None,
            "error_code": None,
            "idempotent_replay": False,
        }

    chat_req = ChatProcessingRequest(
        message_id=msg_id,
        squad_id=squad_id,
        sender_id=sender_id,
        sender_name=sender_name,
        role_title=role_title,
        text=text_content,
        reply_to_message_id=reply_to_id,
    )
    try:
        result = processing_service.process(chat_req)
    except Exception:
        msg_repo.finish_message_workflow(
            msg_id,
            claim_token=claim_token,
            new_status="failed",
            retryable=True,
            error_class="transient",
            error_code="unexpected_processing_error",
        )
        return {
            "data": user_msg,
            "user_message": user_msg,
            "agent_replies": [],
            "processing_status": "failed",
            "routing_status": "error",
            "selected_agent_ids": [],
            "silenced": False,
            "retryable": True,
            "error_class": "transient",
            "error_code": "unexpected_processing_error",
            "idempotent_replay": False,
        }

    if result.processing_status == "failed":
        error_class, retryable = _classify_workflow_error(result.error_code)
        msg_repo.finish_message_workflow(
            msg_id,
            claim_token=claim_token,
            new_status="failed",
            retryable=retryable,
            error_class=error_class,
            error_code=result.error_code,
        )
        return {
            "data": user_msg,
            "user_message": user_msg,
            "agent_replies": [],
            "processing_status": "failed",
            "routing_status": "error",
            "selected_agent_ids": [],
            "silenced": False,
            "retryable": retryable,
            "error_class": error_class,
            "error_code": result.error_code,
            "idempotent_replay": False,
        }

    if result.replies:
        renewed = msg_repo.renew_message_workflow_lease(
            msg_id,
            claim_token=claim_token,
            lease_seconds=_DEFAULT_LEASE_SECONDS,
        )
        if not renewed:
            return _in_flight_response(user_msg)

    persisted_replies: List[Dict[str, Any]] = []
    pipeline_agents = getattr(getattr(processing_service, "pipeline", None), "agents", {}) or {}
    for reply in result.replies:
        agent_obj = pipeline_agents.get(reply.agent_id)
        agent_profile = getattr(agent_obj, "profile", None) if agent_obj is not None else None
        agent_name = (
            agent_profile.get("name")
            if isinstance(agent_profile, dict) and agent_profile.get("name")
            else reply.agent_id
        )
        agent_role = (
            agent_profile.get("role")
            if isinstance(agent_profile, dict) and agent_profile.get("role")
            else "AI Specialist"
        )
        try:
            persisted, _reason, reply_row = msg_repo.persist_agent_reply_fenced(
                trigger_message_id=msg_id,
                claim_token=claim_token,
                reply_data={
                    "id": make_deterministic_agent_reply_id(reply.agent_id, msg_id),
                    "squad_id": squad_id,
                    "sender_id": reply.agent_id,
                    "sender_name": agent_name,
                    "role_title": agent_role,
                    "text": reply.text,
                    "type": "message",
                    "is_agent": True,
                    "agent_id": reply.agent_id,
                    "agent_type": reply.mode,
                    "reply_to": {
                        "id": msg_id,
                        "sender_id": sender_id,
                        "sender_name": sender_name,
                        "is_agent": False,
                    },
                },
            )
        except Exception:
            msg_repo.finish_message_workflow(
                msg_id,
                claim_token=claim_token,
                new_status="failed",
                retryable=True,
                error_class="transient",
                error_code="reply_persistence_error",
            )
            return {
                "data": user_msg,
                "user_message": user_msg,
                "agent_replies": [],
                "processing_status": "failed",
                "routing_status": "error",
                "selected_agent_ids": [],
                "silenced": False,
                "retryable": True,
                "error_class": "transient",
                "error_code": "reply_persistence_error",
                "idempotent_replay": False,
            }
        if not persisted or reply_row is None:
            return _in_flight_response(user_msg)
        persisted_replies.append(reply_row)

    finalized = msg_repo.finish_message_workflow(
        msg_id,
        claim_token=claim_token,
        new_status="completed",
    )
    if not finalized:
        return _in_flight_response(user_msg)

    return {
        "data": user_msg,
        "user_message": user_msg,
        "agent_replies": persisted_replies,
        "processing_status": "completed",
        "routing_status": result.routing_status,
        "selected_agent_ids": result.selected_agent_ids,
        "classification": result.classification,
        "silenced": result.silenced,
        "retryable": False,
        "error_class": None,
        "error_code": None,
        "idempotent_replay": False,
    }

@router.patch("/messages/{message_id}")
async def update_message(
    message_id: str,
    req: MessageUpdate,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    authorizer: SquadMembershipAuthorizer = Depends(get_squad_membership_authorizer),
    msg_repo: MessagesRepository = Depends(get_messages_repository),
):
    """Edit message content or metadata (sender or squad admin/owner only)."""
    target = msg_repo.get_by_id(message_id)
    if not target or not target.get("squad_id"):
        raise HTTPException(status_code=404, detail="Message not found")
    ctx = _authorize_squad(principal, target["squad_id"], authorizer)
    if target.get("sender_id") != str(principal.user_id) and ctx.role not in {"owner", "admin"}:
        raise HTTPException(status_code=403, detail="Only the sender or squad admin can edit this message")

    updated = msg_repo.update(message_id, req.model_dump(exclude_unset=True))
    if not updated:
        raise HTTPException(status_code=404, detail="Message not found")
    return {"data": updated}

@router.post("/messages/{message_id}/reactions")
async def toggle_reaction(
    message_id: str,
    req: ReactionToggleRequest,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    authorizer: SquadMembershipAuthorizer = Depends(get_squad_membership_authorizer),
    msg_repo: MessagesRepository = Depends(get_messages_repository),
):
    """Add or toggle an emoji reaction on a message (verified squad member)."""
    verified_user_id = _resolve_verified_user_id(principal, req.user_id)
    target = msg_repo.get_by_id(message_id)
    if not target or not target.get("squad_id"):
        raise HTTPException(status_code=404, detail="Message not found")
    _authorize_squad(principal, target["squad_id"], authorizer)

    reactions = msg_repo.toggle_reaction(message_id, verified_user_id, req.emoji)
    return {"data": reactions}

@router.delete("/messages/{message_id}")
async def delete_message(
    message_id: str,
    user_id: Optional[str] = Query(None, description="Optional legacy user ID; must match verified token"),
    mode: str = Query("me", pattern="^(me|everyone)$"),
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    authorizer: SquadMembershipAuthorizer = Depends(get_squad_membership_authorizer),
    msg_repo: MessagesRepository = Depends(get_messages_repository),
):
    """Delete message for me (soft-delete) or everyone (hard delete by sender or admin)."""
    verified_user_id = _resolve_verified_user_id(principal, user_id)
    target = msg_repo.get_by_id(message_id)
    if not target or not target.get("squad_id"):
        raise HTTPException(status_code=404, detail="Message not found")
    ctx = _authorize_squad(principal, target["squad_id"], authorizer)

    if mode == "everyone":
        if target.get("sender_id") != verified_user_id and ctx.role not in {"owner", "admin"}:
            raise HTTPException(status_code=403, detail="Only the sender or squad admin can delete for everyone")
        msg_repo.delete_for_everyone(message_id)
    else:
        msg_repo.delete_for_user(message_id, verified_user_id)
    return {"status": "success"}

@router.post("/messages/delete-batch")
async def delete_multiple_messages(
    user_id: Optional[str] = Query(None),
    message_ids: List[str] = Body(...),
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    authorizer: SquadMembershipAuthorizer = Depends(get_squad_membership_authorizer),
    msg_repo: MessagesRepository = Depends(get_messages_repository),
):
    """Delete multiple messages for the authenticated user."""
    verified_user_id = _resolve_verified_user_id(principal, user_id)
    _authorize_message_ids(principal, message_ids, authorizer, msg_repo)
    msg_repo.delete_multiple_for_user(message_ids, verified_user_id)
    return {"status": "success"}

@router.post("/messages/delivered")
async def mark_messages_delivered(
    req: MarkReadRequest,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    authorizer: SquadMembershipAuthorizer = Depends(get_squad_membership_authorizer),
    msg_repo: MessagesRepository = Depends(get_messages_repository),
):
    """Mark messages as delivered to the authenticated user's client."""
    verified_user_id = _resolve_verified_user_id(principal, req.user_id)
    if req.squad_id:
        _authorize_squad(principal, req.squad_id, authorizer)
    if req.message_ids and len(req.message_ids) > 0 and req.message_ids != [req.squad_id]:
        _authorize_message_ids(principal, req.message_ids, authorizer, msg_repo)
        msg_repo.mark_as_delivered(req.message_ids, verified_user_id, req.user_name)
    elif req.squad_id:
        msg_repo.mark_all_in_squad_as_delivered(req.squad_id, verified_user_id, req.user_name)
    return {"status": "success"}

@router.post("/messages/read")
async def mark_messages_read(
    req: MarkReadRequest,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    authorizer: SquadMembershipAuthorizer = Depends(get_squad_membership_authorizer),
    msg_repo: MessagesRepository = Depends(get_messages_repository),
):
    """Mark messages as read by the authenticated user."""
    verified_user_id = _resolve_verified_user_id(principal, req.user_id)
    if req.squad_id:
        _authorize_squad(principal, req.squad_id, authorizer)
    if req.message_ids and len(req.message_ids) > 0 and req.message_ids != [req.squad_id]:
        _authorize_message_ids(principal, req.message_ids, authorizer, msg_repo)
        msg_repo.mark_as_read(req.message_ids, verified_user_id, req.user_name)
    elif req.squad_id:
        msg_repo.mark_all_in_squad_as_read(req.squad_id, verified_user_id, req.user_name)
    return {"status": "success"}

@router.post("/squads/{squad_id}/read")
async def mark_squad_read(
    squad_id: str,
    user_id: Optional[str] = Query(None),
    last_message_id: Optional[str] = Query(None),
    auth_ctx: AuthorizedSquadContext = Depends(get_authorized_squad_context),
    msg_repo: MessagesRepository = Depends(get_messages_repository),
):
    """Atomic O(1) mark entire squad as read for an authorized squad member."""
    verified_user_id = _resolve_verified_user_id(auth_ctx, user_id)
    msg_repo.mark_squad_as_read(auth_ctx.squad_id, verified_user_id, last_message_id)
    return {"status": "success"}

@router.post("/squads/{squad_id}/clear")
async def clear_chat(
    squad_id: str,
    user_id: Optional[str] = Query(None),
    auth_ctx: AuthorizedSquadContext = Depends(get_authorized_squad_context),
    msg_repo: MessagesRepository = Depends(get_messages_repository),
):
    """Clear chat messages for the authenticated squad member without affecting peers."""
    verified_user_id = _resolve_verified_user_id(auth_ctx, user_id)
    msg_repo.clear_chat_for_user(auth_ctx.squad_id, verified_user_id)
    return {"status": "success"}
