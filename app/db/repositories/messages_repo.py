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
        return rows

    def create(self, message_data: Dict[str, Any]) -> Dict[str, Any]:
        payload = {
            "squad_id": message_data["squad_id"],
            "sender_name": message_data["sender_name"],
            "sender_type": message_data.get("sender_type", "human"),
            "content": message_data["content"],
            "attachments": message_data.get("attachments", []),
            "reactions": message_data.get("reactions", {})
        }
        if "sender_id" in message_data and message_data["sender_id"]:
            payload["sender_id"] = message_data["sender_id"]
        if "reply_to" in message_data and message_data["reply_to"]:
            payload["reply_to"] = message_data["reply_to"]

        res = self.client.from_("messages").insert(payload).execute()
        return res.data[0] if (res.data and len(res.data) > 0) else payload

    def update(self, message_id: str, update_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        update_data["updated_at"] = datetime.now(timezone.utc).isoformat()
        res = self.client.from_("messages").update(update_data).eq("id", message_id).execute()
        return res.data[0] if (res.data and len(res.data) > 0) else None

    def toggle_reaction(self, message_id: str, user_id: str, emoji: str) -> Dict[str, Any]:
        msg_res = self.client.from_("messages").select("reactions").eq("id", message_id).maybe_single().execute()
        reactions = (msg_res.data or {}).get("reactions") or {}

        # If user already reacted with this emoji, remove it (toggle off)
        # If user reacted with another emoji, update it (single reaction per user)
        cleaned_reactions = {}
        for em, user_list in reactions.items():
            filtered = [u for u in user_list if u != user_id]
            if filtered:
                cleaned_reactions[em] = filtered

        current_users = reactions.get(emoji, [])
        if user_id not in current_users:
            if emoji not in cleaned_reactions:
                cleaned_reactions[emoji] = []
            cleaned_reactions[emoji].append(user_id)

        self.update(message_id, {"reactions": cleaned_reactions})
        return cleaned_reactions

    def delete_for_user(self, message_id: str, user_id: str) -> bool:
        try:
            self.client.rpc("delete_message_for_user", {"p_message_id": message_id, "p_user_id": user_id}).execute()
        except Exception:
            # Fallback manual update
            msg = self.client.from_("messages").select("deleted_for").eq("id", message_id).maybe_single().execute()
            del_list = list(set(((msg.data or {}).get("deleted_for") or []) + [user_id]))
            self.client.from_("messages").update({"deleted_for": del_list}).eq("id", message_id).execute()
        return True

    def delete_multiple_for_user(self, message_ids: List[str], user_id: str) -> bool:
        try:
            self.client.rpc("delete_multiple_messages_for_user", {"p_message_ids": message_ids, "p_user_id": user_id}).execute()
        except Exception:
            for mid in message_ids:
                self.delete_for_user(mid, user_id)
        return True

    def delete_for_everyone(self, message_id: str) -> bool:
        self.client.from_("messages").delete().eq("id", message_id).execute()
        return True

    def mark_as_delivered(self, message_ids: List[str], user_id: str) -> bool:
        try:
            self.client.rpc("mark_messages_as_delivered", {"p_message_ids": message_ids, "p_user_id": user_id}).execute()
        except Exception:
            pass
        return True

    def mark_as_read(self, message_ids: List[str], user_id: str) -> bool:
        try:
            self.client.rpc("mark_messages_as_read", {"p_message_ids": message_ids, "p_user_id": user_id}).execute()
        except Exception:
            pass
        return True

    def mark_squad_as_read(self, squad_id: str, user_id: str, last_message_id: Optional[str] = None) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            self.client.rpc("mark_squad_as_read", {
                "p_squad_id": squad_id,
                "p_user_id": user_id,
                "p_last_message_id": last_message_id
            }).execute()
        except Exception:
            payload = {"last_read_at": now_iso}
            if last_message_id:
                payload["last_read_message_id"] = last_message_id
            self.client.from_("squad_members").update(payload).eq("squad_id", squad_id).eq("user_id", user_id).execute()
        return True

    def clear_chat_for_user(self, squad_id: str, user_id: str) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        self.client.from_("squad_members").update({"cleared_at": now_iso}).eq("squad_id", squad_id).eq("user_id", user_id).execute()
        return True

messages_repo = MessagesRepository()
