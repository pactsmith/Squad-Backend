from fastapi import APIRouter, HTTPException, Query, Body
from typing import Optional, List, Dict, Any
from app.db.repositories.messages_repo import messages_repo
from app.schemas.message import MessageCreate, MessageUpdate, ReactionToggleRequest, MarkReadRequest, DeleteMessageRequest

router = APIRouter(tags=["Messages & Chat Operations"])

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
async def send_message(squad_id: str, req: MessageCreate):
    """Post a new message to a squad (human or AI agent)."""
    data = req.model_dump()
    data["squad_id"] = squad_id
    new_msg = messages_repo.create(data)
    return {"data": new_msg}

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
