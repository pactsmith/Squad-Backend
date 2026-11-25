from typing import Optional, List, Dict, Any
from app.db.session import supabase_client
from datetime import datetime, timezone

class SquadsRepository:
    def __init__(self, client=None):
        self.client = client or supabase_client

    def list_for_user(self, user_id: str) -> List[Dict[str, Any]]:
        # Find all squad memberships for this user
        memberships_res = self.client.from_("squad_members").select(
            "squad_id, role, cleared_at, joined_at"
        ).eq("user_id", user_id).execute()
        
        memberships = memberships_res.data or []
        if not memberships:
            return []

        squad_ids = [m["squad_id"] for m in memberships]
        squads_res = self.client.from_("squads").select("*").in_("id", squad_ids).execute()
        squad_map = {s["id"]: s for s in (squads_res.data or [])}

        results = []
        for m in memberships:
            sid = m["squad_id"]
            if sid in squad_map:
                squad_obj = dict(squad_map[sid])
                squad_obj["membership"] = m
                squad_obj["user_role"] = m.get("role", "member")
                results.append(squad_obj)
        return results

    def get_by_id(self, squad_id: str) -> Optional[Dict[str, Any]]:
        res = self.client.from_("squads").select("*").eq("id", squad_id).maybe_single().execute()
        return res.data

    def create(self, squad_data: Dict[str, Any], creator_id: Optional[str] = None) -> Dict[str, Any]:
        payload = {
            "name": squad_data["name"],
            "description": squad_data.get("description", ""),
            "avatar_emoji": squad_data.get("avatar_emoji", "🚀"),
            "type": squad_data.get("type", "group"),
            "connected_tools": squad_data.get("connected_tools", []),
            "owner_id": creator_id or squad_data.get("owner_id")
        }
        res = self.client.from_("squads").insert(payload).execute()
        new_squad = res.data[0] if (res.data and len(res.data) > 0) else payload

        # Add creator as owner in squad_members
        if creator_id and "id" in new_squad:
            self.client.from_("squad_members").upsert({
                "squad_id": new_squad["id"],
                "user_id": creator_id,
                "role": "owner"
            }).execute()

        # Add initial members if provided
        initial_members = squad_data.get("initial_member_ids", [])
        for uid in initial_members:
            if uid != creator_id:
                self.client.from_("squad_members").upsert({
                    "squad_id": new_squad["id"],
                    "user_id": uid,
                    "role": "member"
                }).execute()

        return new_squad

    def update(self, squad_id: str, update_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        update_data["updated_at"] = datetime.now(timezone.utc).isoformat()
        res = self.client.from_("squads").update(update_data).eq("id", squad_id).execute()
        return res.data[0] if (res.data and len(res.data) > 0) else None

    def delete(self, squad_id: str) -> bool:
        self.client.from_("squads").delete().eq("id", squad_id).execute()
        return True

    def get_members(self, squad_id: str) -> List[Dict[str, Any]]:
        res = self.client.from_("squad_members").select(
            "id, squad_id, user_id, role, cleared_at, joined_at, profiles(id, full_name, username, email, avatar_url, role_title, is_online)"
        ).eq("squad_id", squad_id).execute()
        return res.data or []

    def add_member(self, squad_id: str, user_id: str, role: str = "member") -> Dict[str, Any]:
        res = self.client.from_("squad_members").upsert({
            "squad_id": squad_id,
            "user_id": user_id,
            "role": role
        }).execute()
        return res.data[0] if (res.data and len(res.data) > 0) else {"squad_id": squad_id, "user_id": user_id, "role": role}

    def remove_member(self, squad_id: str, user_id: str) -> bool:
        self.client.from_("squad_members").delete().eq("squad_id", squad_id).eq("user_id", user_id).execute()
        return True

    def update_member_role(self, squad_id: str, user_id: str, role: str) -> Dict[str, Any]:
        res = self.client.from_("squad_members").update({
            "role": role
        }).eq("squad_id", squad_id).eq("user_id", user_id).execute()
        return res.data[0] if (res.data and len(res.data) > 0) else {"role": role}

    def update_connected_tools(self, squad_id: str, tools: List[Dict[str, Any]]) -> Dict[str, Any]:
        return self.update(squad_id, {"connected_tools": tools})

squads_repo = SquadsRepository()
