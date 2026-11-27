import uuid
from typing import Optional, List, Dict, Any
from app.db.session import supabase_client
from datetime import datetime, timezone

class MessagesRepository:
    def __init__(self, client=None):
        self.client = client or supabase_client

    def fetch_messages(
        self,
        squad_id: str,
        user_id: Optional[str] = None,
        limit: int = 40,
        before_cursor: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        # Fetch member's cleared_at timestamp if user_id is provided
        cleared_at = None
        if user_id:
            try:
                mem_res = self.client.from_("squad_members").select("cleared_at").eq("squad_id", squad_id).eq("user_id", user_id).maybe_single().execute()
                if mem_res.data:
                    cleared_at = mem_res.data.get("cleared_at")
            except Exception:
                pass

        req = self.client.from_("messages").select("*").eq("squad_id", squad_id)
        if cleared_at:
            req = req.gt("created_at", cleared_at)
        if before_cursor:
            req = req.lt("created_at", before_cursor)

        req = req.order("created_at", desc=True).limit(limit)
        res = req.execute()
        rows = res.data or []

        # Filter out deleted_for user if applicable
        if user_id:
            rows = [m for m in rows if not (m.get("deleted_for") and user_id in m.get("deleted_for"))]

        # Reverse to return in chronological ascending order
        rows.reverse()
        for r in rows:
            r["content"] = r.get("text") or r.get("content") or ""
        return rows

    def get_by_id(self, message_id: str) -> Optional[Dict[str, Any]]:
        res = self.client.from_("messages").select("*").eq("id", message_id).maybe_single().execute()
        data = res.data
        if data:
            data["content"] = data.get("text") or data.get("content") or ""
        return data

    def claim_message_workflow(
        self,
        message_data: Dict[str, Any],
        *,
        claim_token: str,
        lease_seconds: int = 60,
        max_attempts: int = 5,
    ) -> tuple[str, Dict[str, Any]]:
        """Atomically claim or reclaim a message workflow via claim_message_workflow RPC."""
        res = self.client.rpc(
            "claim_message_workflow",
            {
                "p_id": message_data["id"],
                "p_squad_id": message_data["squad_id"],
                "p_sender_id": message_data["sender_id"],
                "p_sender_name": message_data.get("sender_name") or "Member",
                "p_role_title": message_data.get("role_title") or "Member",
                "p_text": message_data.get("text") or "",
                "p_type": message_data.get("type") or "message",
                "p_reply_to": message_data.get("reply_to"),
                "p_forwarded": bool(message_data.get("forwarded", False)),
                "p_claim_token": claim_token,
                "p_lease_seconds": lease_seconds,
                "p_max_attempts": max_attempts,
            },
        ).execute()
        payload = res.data[0] if isinstance(res.data, list) else res.data
        outcome = str(payload["outcome"])
        row = dict(payload["message_row"])
        row["content"] = row.get("text") or row.get("content") or ""
        return outcome, row

    def renew_message_workflow_lease(
        self,
        message_id: str,
        *,
        claim_token: str,
        lease_seconds: int = 60,
    ) -> bool:
        """Renew an active, unexpired workflow lease; returns False if lost or expired."""
        res = self.client.rpc(
            "renew_message_workflow_lease",
            {
                "p_id": message_id,
                "p_claim_token": claim_token,
                "p_lease_seconds": lease_seconds,
            },
        ).execute()
        return bool(res.data)

    def persist_agent_reply_fenced(
        self,
        *,
        trigger_message_id: str,
        claim_token: str,
        reply_data: Dict[str, Any],
    ) -> tuple[bool, str, Optional[Dict[str, Any]]]:
        """Persist an agent reply only if claim_token is current and lease is unexpired."""
        res = self.client.rpc(
            "persist_agent_reply_fenced",
            {
                "p_trigger_message_id": trigger_message_id,
                "p_claim_token": claim_token,
                "p_reply_id": reply_data["id"],
                "p_squad_id": reply_data["squad_id"],
                "p_sender_id": reply_data["sender_id"],
                "p_sender_name": reply_data["sender_name"],
                "p_role_title": reply_data["role_title"],
                "p_text": reply_data["text"],
                "p_agent_id": reply_data["agent_id"],
                "p_agent_type": reply_data.get("agent_type") or "reply",
                "p_reply_to": reply_data.get("reply_to"),
            },
        ).execute()
        payload = res.data[0] if isinstance(res.data, list) else res.data
        persisted = bool(payload["persisted"])
        reason = str(payload.get("reason") or "")
        row = dict(payload["reply_row"]) if payload.get("reply_row") else None
        if row is not None:
            row["content"] = row.get("text") or row.get("content") or ""
        return persisted, reason, row

    def finish_message_workflow(
        self,
        message_id: str,
        *,
        claim_token: str,
        new_status: str,
        retryable: bool = False,
        error_class: Optional[str] = None,
        error_code: Optional[str] = None,
    ) -> bool:
        """Finalize workflow state ('completed' or 'failed') fenced by token and lease."""
        res = self.client.rpc(
            "finish_message_workflow",
            {
                "p_id": message_id,
                "p_claim_token": claim_token,
                "p_new_status": new_status,
                "p_retryable": retryable,
                "p_error_class": error_class,
                "p_error_code": error_code,
            },
        ).execute()
        return bool(res.data)

    def claim_or_get_user_message(self, message_data: Dict[str, Any]) -> tuple[Dict[str, Any], bool]:
        """Durably claim a user message ID in public.messages.

        Returns (message_row, newly_claimed). If the primary key already exists,
        fetches and returns the existing row with newly_claimed=False.
        """
        try:
            row = self.create(message_data)
            return row, True
        except Exception as exc:
            err_text = str(exc).lower()
            is_duplicate = "23505" in err_text or "duplicate" in err_text or "unique" in err_text
            if not is_duplicate:
                raise
            existing = self.get_by_id(str(message_data.get("id", "")))
            if existing is None:
                raise
            return existing, False

    def create_idempotent_agent_reply(self, reply_data: Dict[str, Any]) -> Dict[str, Any]:
        """Persist an agent reply idempotently using its deterministic message ID."""
        try:
            return self.create(reply_data)
        except Exception as exc:
            err_text = str(exc).lower()
            is_duplicate = "23505" in err_text or "duplicate" in err_text or "unique" in err_text
            if not is_duplicate:
                raise
            existing = self.get_by_id(str(reply_data.get("id", "")))
            if existing is None:
                raise
            return existing

    def list_agent_replies_for_trigger(self, squad_id: str, trigger_message_id: str) -> List[Dict[str, Any]]:
        res = (
            self.client.from_("messages")
            .select("*")
            .eq("squad_id", squad_id)
            .eq("is_agent", True)
            .order("created_at", desc=False)
            .execute()
        )
        replies: List[Dict[str, Any]] = []
        for row in (res.data or []):
            reply_to = row.get("reply_to")
            if isinstance(reply_to, dict) and reply_to.get("id") == trigger_message_id:
                item = dict(row)
                item["content"] = item.get("text") or item.get("content") or ""
                replies.append(item)
        return replies

    def create(self, message_data: Dict[str, Any]) -> Dict[str, Any]:
        msg_id = message_data.get("id") or str(uuid.uuid4())
        text_content = message_data.get("text") or message_data.get("content") or ""
        role_title = message_data.get("role_title") or message_data.get("role") or "Software Engineer"
        sender_id = message_data.get("sender_id") or "user"
        sender_name = message_data.get("sender_name") or "Member"
        
        payload = {
            "id": msg_id,
            "squad_id": message_data["squad_id"],
            "sender_id": sender_id,
            "sender_name": sender_name,
            "role_title": role_title,
            "text": text_content,
            "type": message_data.get("type", "message"),
            "is_agent": bool(message_data.get("is_agent") or (message_data.get("sender_type") == "agent")),
            "agent_id": message_data.get("agent_id"),
            "tool_used": message_data.get("tool_used"),
            "reactions": message_data.get("reactions") or {}
        }
        if "reply_to" in message_data and message_data["reply_to"]:
            payload["reply_to"] = message_data["reply_to"]
        if "forwarded" in message_data and message_data["forwarded"] is not None:
            payload["forwarded"] = bool(message_data["forwarded"])

        res = self.client.from_("messages").insert(payload).execute()
        row = res.data[0] if (res.data and len(res.data) > 0) else payload
        row["content"] = row.get("text") or text_content
        return row

    def update(self, message_id: str, update_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        payload = {}
        if "text" in update_data or "content" in update_data:
            payload["text"] = update_data.get("text") or update_data.get("content")
        if "reactions" in update_data and update_data["reactions"] is not None:
            payload["reactions"] = update_data["reactions"]
        if "is_pinned" in update_data and update_data["is_pinned"] is not None:
            payload["is_pinned"] = update_data["is_pinned"]
        if "is_starred" in update_data and update_data["is_starred"] is not None:
            payload["is_starred"] = update_data["is_starred"]
        if "forwarded" in update_data and update_data["forwarded"] is not None:
            payload["forwarded"] = update_data["forwarded"]
        if "deleted_for" in update_data and update_data["deleted_for"] is not None:
            payload["deleted_for"] = update_data["deleted_for"]

        if payload:
            res = self.client.from_("messages").update(payload).eq("id", message_id).execute()
            row = res.data[0] if (res.data and len(res.data) > 0) else payload
            row["content"] = row.get("text") or ""
            return row
        return None

    def toggle_reaction(self, message_id: str, user_id: str, emoji: str) -> Dict[str, Any]:
        msg_res = self.client.from_("messages").select("reactions").eq("id", message_id).maybe_single().execute()
        reactions = (msg_res.data or {}).get("reactions") or {}

        cleaned_reactions = {}
        for em, user_list in reactions.items():
            filtered = [u for u in user_list if u != user_id]
            if filtered:
                cleaned_reactions[em] = filtered

        current_users = reactions.get(emoji, [])
        if user_id in current_users:
            pass  # removed in cleaned_reactions
        else:
            cleaned_reactions[emoji] = [*cleaned_reactions.get(emoji, []), user_id]

        self.client.from_("messages").update({"reactions": cleaned_reactions}).eq("id", message_id).execute()
        return cleaned_reactions

    def delete_for_user(self, message_id: str, user_id: str) -> bool:
        msg_res = self.client.from_("messages").select("deleted_for").eq("id", message_id).maybe_single().execute()
        deleted_for = (msg_res.data or {}).get("deleted_for") or []
        if user_id not in deleted_for:
            deleted_for.append(user_id)
            self.client.from_("messages").update({"deleted_for": deleted_for}).eq("id", message_id).execute()
        return True

    def delete_for_everyone(self, message_id: str) -> bool:
        self.client.from_("messages").delete().eq("id", message_id).execute()
        return True

    def delete_multiple_for_user(self, message_ids: List[str], user_id: str) -> bool:
        for mid in message_ids:
            self.delete_for_user(mid, user_id)
        return True

    def mark_as_delivered(self, message_ids: List[str], user_id: str, user_name: Optional[str] = None) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        u_name = user_name or "Recipient"
        for mid in message_ids:
            try:
                res = self.client.from_("messages").select("delivered_to").eq("id", mid).maybe_single().execute()
                delivered_to = (res.data or {}).get("delivered_to") or []
                if not any(d.get("user_id") == user_id for d in delivered_to if isinstance(d, dict)):
                    delivered_to.append({"user_id": user_id, "user_name": u_name, "delivered_at": now_iso})
                    self.client.from_("messages").update({"delivered_to": delivered_to}).eq("id", mid).execute()
            except Exception as e:
                logger.warning(f"Error marking message {mid} delivered: {e}")
        return True

    def mark_as_read(self, message_ids: List[str], user_id: str, user_name: Optional[str] = None) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        u_name = user_name or "Recipient"
        for mid in message_ids:
            try:
                res = self.client.from_("messages").select("read_by, delivered_to").eq("id", mid).maybe_single().execute()
                data = res.data or {}
                read_by = data.get("read_by") or []
                delivered_to = data.get("delivered_to") or []
                updates = {}
                if not any(r.get("user_id") == user_id for r in read_by if isinstance(r, dict)):
                    read_by.append({"user_id": user_id, "user_name": u_name, "read_at": now_iso})
                    updates["read_by"] = read_by
                if not any(d.get("user_id") == user_id for d in delivered_to if isinstance(d, dict)):
                    delivered_to.append({"user_id": user_id, "user_name": u_name, "delivered_at": now_iso})
                    updates["delivered_to"] = delivered_to
                if updates:
                    self.client.from_("messages").update(updates).eq("id", mid).execute()
            except Exception as e:
                logger.warning(f"Error marking message {mid} read: {e}")
        return True

    def mark_all_in_squad_as_delivered(self, squad_id: str, user_id: str, user_name: Optional[str] = None) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        u_name = user_name or "Recipient"
        try:
            res = self.client.from_("messages").select("id, delivered_to").eq("squad_id", squad_id).neq("sender_id", user_id).execute()
            for m in (res.data or []):
                mid = m.get("id")
                delivered_to = m.get("delivered_to") or []
                if not any(d.get("user_id") == user_id for d in delivered_to if isinstance(d, dict)):
                    delivered_to.append({"user_id": user_id, "user_name": u_name, "delivered_at": now_iso})
                    self.client.from_("messages").update({"delivered_to": delivered_to}).eq("id", mid).execute()
        except Exception as e:
            logger.warning(f"Error marking squad {squad_id} messages delivered: {e}")
        return True

    def mark_all_in_squad_as_read(self, squad_id: str, user_id: str, user_name: Optional[str] = None) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        u_name = user_name or "Recipient"
        try:
            res = self.client.from_("messages").select("id, read_by, delivered_to").eq("squad_id", squad_id).neq("sender_id", user_id).execute()
            for m in (res.data or []):
                mid = m.get("id")
                read_by = m.get("read_by") or []
                delivered_to = m.get("delivered_to") or []
                updates = {}
                if not any(r.get("user_id") == user_id for r in read_by if isinstance(r, dict)):
                    read_by.append({"user_id": user_id, "user_name": u_name, "read_at": now_iso})
                    updates["read_by"] = read_by
                if not any(d.get("user_id") == user_id for d in delivered_to if isinstance(d, dict)):
                    delivered_to.append({"user_id": user_id, "user_name": u_name, "delivered_at": now_iso})
                    updates["delivered_to"] = delivered_to
                if updates:
                    self.client.from_("messages").update(updates).eq("id", mid).execute()
        except Exception as e:
            logger.warning(f"Error marking squad {squad_id} messages read: {e}")
        return True

    def mark_squad_as_read(self, squad_id: str, user_id: str, last_message_id: Optional[str] = None) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            self.client.rpc("mark_squad_read_watermark", {
                "p_squad_id": squad_id,
                "p_user_id": user_id,
                "p_message_id": last_message_id
            }).execute()
        except Exception:
            # Fallback to direct squad_members update if RPC not loaded
            try:
                self.client.from_("squad_members").update({
                    "is_unread": False
                }).eq("squad_id", squad_id).eq("user_id", user_id).execute()
            except Exception:
                pass
        return True

    def clear_chat_for_user(self, squad_id: str, user_id: str) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        self.client.from_("squad_members").update({
            "cleared_at": now_iso
        }).eq("squad_id", squad_id).eq("user_id", user_id).execute()
        return True

messages_repo = MessagesRepository()
