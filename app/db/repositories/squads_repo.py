import uuid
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
                # Normalize title/name and icon/avatar_emoji for client compatibility
                squad_obj["name"] = squad_obj.get("title") or squad_obj.get("name")
                squad_obj["title"] = squad_obj.get("title") or squad_obj.get("name")
                squad_obj["icon"] = squad_obj.get("icon") or squad_obj.get("avatar_emoji") or "hub"
                results.append(squad_obj)
        return results

    def get_by_id(self, squad_id: str) -> Optional[Dict[str, Any]]:
        res = self.client.from_("squads").select("*").eq("id", squad_id).maybe_single().execute()
        data = res.data
        if data:
            data["name"] = data.get("title") or data.get("name")
            data["title"] = data.get("title") or data.get("name")
            data["icon"] = data.get("icon") or data.get("avatar_emoji") or "hub"
        return data

    def create(self, squad_data: Dict[str, Any], creator_id: Optional[str] = None) -> Dict[str, Any]:
        squad_id = squad_data.get("id") or str(uuid.uuid4())
        title = squad_data.get("title") or squad_data.get("name", "New Squad")
        icon = squad_data.get("icon") or squad_data.get("avatar_emoji") or "hub"
        
        payload = {
            "id": squad_id,
            "title": title,
            "description": squad_data.get("description", ""),
            "icon": icon,
            "type": squad_data.get("type", "group"),
            "tags": squad_data.get("tags", []),
            "governance": squad_data.get("governance", {
                "membersCanInvite": True,
                "adminOnlyMessaging": False,
                "requireAdminApprovalForTasks": True,
                "aiRecordingConsentRequired": True,
                "allowMemberAgentInvoking": True
            }),
            "permanent_agent_ids": squad_data.get("permanent_agent_ids") or squad_data.get("permanentAgentIds", ["backend-eng", "qa-agent"]),
            "connected_tools": squad_data.get("connected_tools", [])
        }
        owner = creator_id or squad_data.get("owner_id")
        if owner:
            payload["owner_id"] = owner

        res = self.client.from_("squads").insert(payload).execute()
        new_squad = res.data[0] if (res.data and len(res.data) > 0) else payload

        # Add creator as owner in squad_members
        if owner and "id" in new_squad:
            self.client.from_("squad_members").upsert({
                "squad_id": new_squad["id"],
                "user_id": owner,
                "role": "owner"
            }).execute()

        # Add initial members if provided
        initial_members = squad_data.get("initial_member_ids", [])
        for uid in initial_members:
            if uid != owner:
                self.client.from_("squad_members").upsert({
                    "squad_id": new_squad["id"],
                    "user_id": uid,
                    "role": "member"
                }).execute()

        new_squad["title"] = title
        new_squad["name"] = title
        new_squad["icon"] = icon
        return new_squad

    def update(self, squad_id: str, update_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        # Normalize fields
        payload = {}
        if "title" in update_data or "name" in update_data:
            payload["title"] = update_data.get("title") or update_data.get("name")
        if "icon" in update_data or "avatar_emoji" in update_data:
            payload["icon"] = update_data.get("icon") or update_data.get("avatar_emoji")
        if "description" in update_data:
            payload["description"] = update_data["description"]
        if "tags" in update_data:
            payload["tags"] = update_data["tags"]
        if "governance" in update_data:
            payload["governance"] = update_data["governance"]
        if "connected_tools" in update_data:
            payload["connected_tools"] = update_data["connected_tools"]
        if "permanent_agent_ids" in update_data:
            payload["permanent_agent_ids"] = update_data["permanent_agent_ids"]

        if payload:
            res = self.client.from_("squads").update(payload).eq("id", squad_id).execute()
            return res.data[0] if (res.data and len(res.data) > 0) else payload
        return self.get_by_id(squad_id)

    def delete(self, squad_id: str) -> bool:
        self.client.from_("squads").delete().eq("id", squad_id).execute()
        return True

    def get_members(self, squad_id: str) -> List[Dict[str, Any]]:
        res = self.client.from_("squad_members").select(
            "squad_id, user_id, role, cleared_at, joined_at, profiles(id, full_name, username, email, avatar_url, role_title, is_online, last_seen_at)"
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
