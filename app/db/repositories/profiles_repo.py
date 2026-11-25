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

    def update(self, user_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        payload = {}
        if "full_name" in updates or "name" in updates:
            payload["full_name"] = updates.get("full_name") or updates.get("name")
        if "username" in updates and updates["username"]:
            payload["username"] = updates["username"].strip().lower().lstrip("@")
        if "role_title" in updates or "role" in updates:
            payload["role_title"] = updates.get("role_title") or updates.get("role")
        if "avatar_url" in updates:
            payload["avatar_url"] = updates["avatar_url"]
        if "avatar_initials" in updates:
            payload["avatar_initials"] = updates["avatar_initials"]
        elif "full_name" in payload and payload["full_name"]:
            words = payload["full_name"].strip().split(" ")
            payload["avatar_initials"] = (words[0][0] + (words[1][0] if len(words) > 1 else words[0][:1])).upper()
        if "bio" in updates:
            payload["bio"] = updates["bio"]
        if "preferences" in updates and updates["preferences"] is not None:
            payload["preferences"] = updates["preferences"]
        if "is_online" in updates and updates["is_online"] is not None:
            payload["is_online"] = updates["is_online"]
        if "email" in updates and updates["email"]:
            payload["email"] = updates["email"].strip().lower()

        payload["updated_at"] = datetime.now(timezone.utc).isoformat()

        res = self.client.from_("profiles").update(payload).eq("id", user_id).execute()
        if res.data and len(res.data) > 0:
            return res.data[0]
        return self.get_by_id(user_id) or payload

    def upsert(self, profile_data: Dict[str, Any]) -> Dict[str, Any]:
        user_id = profile_data.get("id")
        if user_id:
            existing = self.get_by_id(user_id)
            if existing:
                return self.update(user_id, profile_data)

        email = profile_data.get("email", "").strip().lower()
        if not email and user_id:
            existing = self.get_by_id(user_id)
            if existing:
                email = existing.get("email", "")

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
        if user_id:
            payload["id"] = user_id

        res = self.client.from_("profiles").upsert(payload).execute()
        if res.data and len(res.data) > 0:
            return res.data[0]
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
