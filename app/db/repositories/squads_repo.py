import hashlib
import uuid
from typing import Optional, List, Dict, Any
from app.db.session import supabase_client
from app.schemas.squad import normalize_permanent_agent_ids, validate_permanent_agent_ids
from datetime import datetime, timezone

def compute_canonical_direct_id(user_1: str, user_2: str) -> str:
    """Compute deterministic SHA-256 canonical DM identity regardless of participant order."""
    sorted_ids = sorted([str(user_1).strip(), str(user_2).strip()])
    pair_digest = hashlib.sha256(f"{sorted_ids[0]}:{sorted_ids[1]}".encode("utf-8")).hexdigest()[:24]
    return f"dm-{pair_digest}"


def compute_legacy_direct_id(user_1: str, user_2: str) -> str:
    """Compute legacy truncated DM identity (dm-{uid1[:8]}-{uid2[:8]}) for backward compatibility."""
    sorted_ids = sorted([str(user_1).strip(), str(user_2).strip()])
    return f"dm-{sorted_ids[0][:8]}-{sorted_ids[1][:8]}"


class SquadsRepository:
    def __init__(self, client=None):
        self.client = client or supabase_client

    def list_for_user(self, user_id: str) -> List[Dict[str, Any]]:
        # Find all squad memberships for this user
        memberships_res = self.client.from_("squad_members").select(
            "squad_id, user_id, role, is_pinned, is_archived, is_muted, is_favourite, is_unread, cleared_at, joined_at"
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
                squad_obj["ownerId"] = squad_obj.get("owner_id")
                raw_agents = squad_obj.get("permanent_agent_ids")
                squad_obj["permanentAgentIds"] = list(raw_agents) if isinstance(raw_agents, list) else []
                squad_obj["connectedTools"] = squad_obj.get("connected_tools") or []
                squad_obj["isPinned"] = bool(m.get("is_pinned", False))
                squad_obj["isArchived"] = bool(m.get("is_archived", False))
                squad_obj["isMuted"] = bool(m.get("is_muted", False))
                squad_obj["isFavourite"] = bool(m.get("is_favourite", False))
                squad_obj["isUnread"] = bool(m.get("is_unread", False))
                squad_obj["clearedAt"] = m.get("cleared_at")
                results.append(squad_obj)
        return results

    def get_by_id(self, squad_id: str) -> Optional[Dict[str, Any]]:
        res = self.client.from_("squads").select("*").eq("id", squad_id).maybe_single().execute()
        data = res.data
        if data:
            data["name"] = data.get("title") or data.get("name")
            data["title"] = data.get("title") or data.get("name")
            data["icon"] = data.get("icon") or data.get("avatar_emoji") or "hub"
            data["ownerId"] = data.get("owner_id")
            raw_agents = data.get("permanent_agent_ids")
            data["permanentAgentIds"] = list(raw_agents) if isinstance(raw_agents, list) else []
            data["connectedTools"] = data.get("connected_tools") or []
        return data

    def create(self, squad_data: Dict[str, Any], creator_id: Optional[str] = None) -> Dict[str, Any]:
        squad_id = squad_data.get("id") or str(uuid.uuid4())
        title = squad_data.get("title") or squad_data.get("name", "New Squad")
        icon = squad_data.get("icon") or squad_data.get("avatar_emoji") or "hub"
        owner = creator_id or squad_data.get("owner_id") or squad_data.get("ownerId")

        if "permanent_agent_ids" in squad_data and squad_data["permanent_agent_ids"] is not None:
            raw_agent_ids = squad_data["permanent_agent_ids"]
        elif "permanentAgentIds" in squad_data and squad_data["permanentAgentIds"] is not None:
            raw_agent_ids = squad_data["permanentAgentIds"]
        else:
            raw_agent_ids = None
        permanent_agent_ids = normalize_permanent_agent_ids(raw_agent_ids)

        payload = {
            "id": squad_id,
            "title": title,
            "description": squad_data.get("description", ""),
            "icon": icon,
            "type": squad_data.get("type", "group"),
            "tags": squad_data.get("tags") or ["General"],
            "governance": squad_data.get("governance") or {
                "membersCanInvite": True,
                "adminOnlyMessaging": False,
                "requireAdminApprovalForTasks": True,
                "aiRecordingConsentRequired": True,
                "allowMemberAgentInvoking": True
            },
            "permanent_agent_ids": permanent_agent_ids,
            "connected_tools": squad_data.get("connected_tools") or squad_data.get("connectedTools", [])
        }

        res = self.client.from_("squads").insert(payload).execute()
        new_squad = res.data[0] if (res.data and len(res.data) > 0) else payload

        # Add creator as owner in squad_members
        if owner and "id" in new_squad:
            self.client.from_("squad_members").upsert({
                "squad_id": new_squad["id"],
                "user_id": owner,
                "role": "owner",
                "is_pinned": False,
                "is_archived": False,
                "is_muted": False,
                "is_favourite": False,
                "is_unread": False
            }).execute()

        # Add initial members if provided
        initial_members = squad_data.get("initial_member_ids", [])
        for uid in initial_members:
            if uid != owner:
                self.client.from_("squad_members").upsert({
                    "squad_id": new_squad["id"],
                    "user_id": uid,
                    "role": "member",
                    "is_pinned": False,
                    "is_archived": False,
                    "is_muted": False,
                    "is_favourite": False,
                    "is_unread": False
                }).execute()

        new_squad["title"] = title
        new_squad["name"] = title
        new_squad["icon"] = icon
        new_squad["ownerId"] = owner
        return new_squad

    def update(self, squad_id: str, update_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        payload = {}
        if "title" in update_data or "name" in update_data:
            payload["title"] = update_data.get("title") or update_data.get("name")
        if "description" in update_data and update_data["description"] is not None:
            payload["description"] = update_data["description"]
        if "icon" in update_data or "avatar_emoji" in update_data:
            payload["icon"] = update_data.get("icon") or update_data.get("avatar_emoji")
        if "tags" in update_data and update_data["tags"] is not None:
            payload["tags"] = update_data["tags"]
        if "governance" in update_data and update_data["governance"] is not None:
            payload["governance"] = update_data["governance"]
        if "connected_tools" in update_data and update_data["connected_tools"] is not None:
            payload["connected_tools"] = update_data["connected_tools"]
        elif "connectedTools" in update_data and update_data["connectedTools"] is not None:
            payload["connected_tools"] = update_data["connectedTools"]
        if "permanent_agent_ids" in update_data and update_data["permanent_agent_ids"] is not None:
            payload["permanent_agent_ids"] = validate_permanent_agent_ids(update_data["permanent_agent_ids"])
        elif "permanentAgentIds" in update_data and update_data["permanentAgentIds"] is not None:
            payload["permanent_agent_ids"] = validate_permanent_agent_ids(update_data["permanentAgentIds"])

        if payload:
            res = self.client.from_("squads").update(payload).eq("id", squad_id).execute()
            row = res.data[0] if (res.data and len(res.data) > 0) else payload
            row["title"] = row.get("title") or row.get("name")
            row["name"] = row.get("title") or row.get("name")
            row["icon"] = row.get("icon") or row.get("avatar_emoji")
            return row
        return self.get_by_id(squad_id)

    def delete(self, squad_id: str) -> bool:
        self.client.from_("squads").delete().eq("id", squad_id).execute()
        return True

    def get_members(self, squad_id: str) -> List[Dict[str, Any]]:
        res = self.client.from_("squad_members").select(
            "squad_id, user_id, role, cleared_at, joined_at, is_pinned, is_archived, is_muted, is_favourite, is_unread, profiles(id, full_name, username, email, avatar_url, role_title, is_online, last_seen_at)"
        ).eq("squad_id", squad_id).execute()
        return res.data or []

    def get_membership(self, squad_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        res = self.client.from_("squad_members").select(
            "squad_id, user_id, role"
        ).eq("squad_id", squad_id).eq("user_id", user_id).maybe_single().execute()
        return res.data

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

    def update_member_chat_state(self, squad_id: str, user_id: str, state_data: Dict[str, Any]) -> Dict[str, Any]:
        payload = {}
        for key in ["is_pinned", "is_archived", "is_muted", "is_favourite", "is_unread", "cleared_at"]:
            camel = "".join(w.capitalize() if i > 0 else w for i, w in enumerate(key.split("_")))
            if key in state_data:
                payload[key] = state_data[key]
            elif camel in state_data:
                payload[key] = state_data[camel]

        if payload:
            res = self.client.from_("squad_members").update(payload).eq("squad_id", squad_id).eq("user_id", user_id).execute()
            return res.data[0] if (res.data and len(res.data) > 0) else payload
        return {"status": "unchanged"}

    def update_connected_tools(self, squad_id: str, tools: List[Dict[str, Any]]) -> Dict[str, Any]:
        res = self.client.from_("squads").update({"connected_tools": tools}).eq("id", squad_id).execute()
        return res.data[0] if (res.data and len(res.data) > 0) else {"connected_tools": tools}

    def get_or_create_direct_chat(
        self,
        initiating_user_id: str,
        target_user_id: str,
        target_title: str = "Direct Chat",
    ) -> Dict[str, Any]:
        """Idempotently resolve or create a 2-participant direct conversation."""
        sorted_ids = sorted([str(initiating_user_id).strip(), str(target_user_id).strip()])
        direct_id = compute_canonical_direct_id(sorted_ids[0], sorted_ids[1])

        # 1. Check canonical direct conversation
        existing = self.get_by_id(direct_id)
        if existing:
            return existing

        # 2. Check legacy direct conversation between same two users to preserve message history
        legacy_id = compute_legacy_direct_id(sorted_ids[0], sorted_ids[1])
        existing_legacy = self.get_by_id(legacy_id)
        if existing_legacy:
            return existing_legacy

        # 3. Check squad_members for any existing direct chat linking both participants
        try:
            m1_res = self.client.from_("squad_members").select("squad_id").eq("user_id", sorted_ids[0]).execute()
            m2_res = self.client.from_("squad_members").select("squad_id").eq("user_id", sorted_ids[1]).execute()
            squad_ids_1 = {m["squad_id"] for m in (m1_res.data or []) if isinstance(m, dict) and "squad_id" in m}
            squad_ids_2 = {m["squad_id"] for m in (m2_res.data or []) if isinstance(m, dict) and "squad_id" in m}
            common_squad_ids = squad_ids_1.intersection(squad_ids_2)
            for sid in common_squad_ids:
                if isinstance(sid, str) and sid.startswith("dm-"):
                    chat = self.get_by_id(sid)
                    if chat and chat.get("type") == "direct":
                        return chat
        except Exception:
            pass

        # 4. Create authoritative canonical direct conversation
        payload = {
            "id": direct_id,
            "title": target_title,
            "description": "Direct conversation",
            "icon": "person",
            "type": "direct",
            "owner_id": initiating_user_id,
            "tags": ["Direct"],
            "permanent_agent_ids": [],
            "connected_tools": [],
            "is_warning": False,
        }
        res = self.client.from_("squads").insert(payload).execute()
        created = res.data[0] if (res.data and len(res.data) > 0) else payload

        self.client.from_("squad_members").upsert([
            {"squad_id": direct_id, "user_id": sorted_ids[0], "role": "member"},
            {"squad_id": direct_id, "user_id": sorted_ids[1], "role": "member"},
        ], on_conflict="squad_id,user_id").execute()

        return created

squads_repo = SquadsRepository()
