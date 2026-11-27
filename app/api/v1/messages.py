import uuid
from fastapi import APIRouter, Depends, HTTPException, Query, Body, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from typing import Optional, List, Dict, Any
from app.db.repositories.messages_repo import MessagesRepository, messages_repo
from app.schemas.chat_processing import ChatProcessingRequest
from app.schemas.message import MessageCreate, MessageUpdate, ReactionToggleRequest, MarkReadRequest, DeleteMessageRequest
from app.security.squad_access import AuthorizedSquadContext, get_authorized_squad_context
from app.services.chat_processing_service import (
    ChatProcessingService,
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
    return build_default_chat_processing_service()

@router.get("/squads/{squad_id}/messages")
async def get_messages(
    squad_id: str,
    user_id: Optional[str] = Query(None, description="Current user ID for cleared_at & deleted_for filtering"),
    limit: int = Query(40, ge=1, le=100),
    before_cursor: Optional[str] = Query(None, description="ISO timestamp cursor for backwards pagination")
):
    """Fetch cursor-paginated messages for a squad."""
    messages = messages_repo.fetch_messages(
        squad_id=squad_id,
        user_id=user_id,
        limit=limit,
        before_cursor=before_cursor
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
    outcome, raw_user_msg = msg_repo.claim_message_workflow(
        user_payload,
        claim_token=claim_token,
        lease_seconds=_DEFAULT_LEASE_SECONDS,
        max_attempts=_MAX_WORKFLOW_ATTEMPTS,
    )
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
async def update_message(message_id: str, req: MessageUpdate):
    """Edit message content or metadata."""
    updated = messages_repo.update(message_id, req.model_dump(exclude_unset=True))
    if not updated:
        raise HTTPException(status_code=404, detail="Message not found")
    return {"data": updated}

@router.post("/messages/{message_id}/reactions")
async def toggle_reaction(message_id: str, req: ReactionToggleRequest):
    """Add or toggle an emoji reaction on a message."""
    reactions = messages_repo.toggle_reaction(message_id, req.user_id, req.emoji)
    return {"data": reactions}

@router.delete("/messages/{message_id}")
async def delete_message(
    message_id: str,
    user_id: Optional[str] = Query(None, description="User ID requesting delete"),
    mode: str = Query("me", pattern="^(me|everyone)$")
):
    """Delete message for me (soft-delete) or everyone (hard delete)."""
    if mode == "everyone":
        messages_repo.delete_for_everyone(message_id)
    else:
        if not user_id:
            raise HTTPException(status_code=400, detail="user_id is required when mode is 'me'")
        messages_repo.delete_for_user(message_id, user_id)
    return {"status": "success"}

@router.post("/messages/delete-batch")
async def delete_multiple_messages(user_id: str = Query(...), message_ids: List[str] = Body(...)):
    """Delete multiple messages for a user (clear history)."""
    messages_repo.delete_multiple_for_user(message_ids, user_id)
    return {"status": "success"}

@router.post("/messages/delivered")
async def mark_messages_delivered(req: MarkReadRequest):
    """Mark messages as delivered to the user's client."""
    if req.message_ids and len(req.message_ids) > 0 and req.message_ids != [req.squad_id]:
        messages_repo.mark_as_delivered(req.message_ids, req.user_id, req.user_name)
    elif req.squad_id:
        messages_repo.mark_all_in_squad_as_delivered(req.squad_id, req.user_id, req.user_name)
    return {"status": "success"}

@router.post("/messages/read")
async def mark_messages_read(req: MarkReadRequest):
    """Mark messages as read by the user."""
    if req.message_ids and len(req.message_ids) > 0 and req.message_ids != [req.squad_id]:
        messages_repo.mark_as_read(req.message_ids, req.user_id, req.user_name)
    elif req.squad_id:
        messages_repo.mark_all_in_squad_as_read(req.squad_id, req.user_id, req.user_name)
    return {"status": "success"}

@router.post("/squads/{squad_id}/read")
async def mark_squad_read(
    squad_id: str,
    user_id: str = Query(...),
    last_message_id: Optional[str] = Query(None)
):
    """Atomic O(1) mark entire squad as read using watermark."""
    messages_repo.mark_squad_as_read(squad_id, user_id, last_message_id)
    return {"status": "success"}

@router.post("/squads/{squad_id}/clear")
async def clear_chat(squad_id: str, user_id: str = Query(...)):
    """Clear chat messages for the current user without affecting peers."""
    messages_repo.clear_chat_for_user(squad_id, user_id)
    return {"status": "success"}
