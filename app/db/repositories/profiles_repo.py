from typing import Optional, List, Dict, Any
from app.db.session import supabase_client
from datetime import datetime, timezone

class ProfilesRepository:
    def __init__(self, client=None):
        self.client = client or supabase_client

    def get_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        res = self.client.from_("profiles").select("*").eq("id", user_id).maybe_single().execute()
        return res.data

    def get_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        normalized = email.strip().lower()
        res = self.client.from_("profiles").select("*").ilike("email", normalized).maybe_single().execute()
        return res.data

    def get_by_username_or_email(self, identifier: str) -> Optional[Dict[str, Any]]:
        clean = identifier.strip().lower().lstrip("@")
        res = self.client.from_("profiles").select("*").or_(f"email.ilike.{clean},username.ilike.{clean}").maybe_single().execute()
        return res.data

    def search(self, query: str = "", exclude_user_id: Optional[str] = None, limit: int = 25) -> List[Dict[str, Any]]:
        req = self.client.from_("profiles").select("id, full_name, username, email, role_title, avatar_initials, avatar_url, bio, is_online, last_seen_at").order("full_name").limit(limit)
        if exclude_user_id:
            req = req.neq("id", exclude_user_id)
        clean = query.strip().lower().lstrip("@")
        if clean:
            req = req.or_(f"username.ilike.%{clean}%,full_name.ilike.%{clean}%,email.ilike.%{clean}%")
        res = req.execute()
        return res.data or []

    def upsert(self, profile_data: Dict[str, Any]) -> Dict[str, Any]:
        email = profile_data.get("email", "").strip().lower()
        username = profile_data.get("username", email.split("@")[0] if email else "").strip().lower().lstrip("@")
        now_iso = datetime.now(timezone.utc).isoformat()
        
        payload = {
            "email": email,
            "username": username,
            "full_name": profile_data.get("full_name") or profile_data.get("name"),
            "role_title": profile_data.get("role_title") or profile_data.get("role") or "Software Engineer",
            "avatar_initials": profile_data.get("avatar_initials") or (profile_data.get("name") or "US")[:2].upper(),
            "is_online": profile_data.get("is_online", True),
            "updated_at": now_iso
        }
        if "avatar_url" in profile_data:
            payload["avatar_url"] = profile_data["avatar_url"]
        if "bio" in profile_data:
            payload["bio"] = profile_data["bio"]
        if "preferences" in profile_data and profile_data["preferences"] is not None:
            payload["preferences"] = profile_data["preferences"]
        if "id" in profile_data and profile_data["id"]:
            payload["id"] = profile_data["id"]

        res = self.client.from_("profiles").upsert(payload).execute()
        if res.data and len(res.data) > 0:
            return res.data[0]
        # Return fallback if upsert didn't return row
        return self.get_by_email(email) or payload

    def update_preferences(self, user_id: str, preferences: Dict[str, Any]) -> Dict[str, Any]:
        existing = self.get_by_id(user_id) or {}
        merged = {**(existing.get("preferences") or {}), **preferences}
        now_iso = datetime.now(timezone.utc).isoformat()
        res = self.client.from_("profiles").update({
            "preferences": merged,
            "updated_at": now_iso
        }).eq("id", user_id).execute()
        return res.data[0] if (res.data and len(res.data) > 0) else {"preferences": merged}

    def update_presence(self, user_id: str, is_online: bool, last_seen_at: Optional[str] = None) -> bool:
        now_iso = last_seen_at or datetime.now(timezone.utc).isoformat()
        self.client.from_("profiles").update({
            "is_online": is_online,
            "last_seen_at": now_iso
        }).eq("id", user_id).execute()
        return True

profiles_repo = ProfilesRepository()
