from __future__ import annotations

import sys
import unittest
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.v1.messages import (
    get_messages_repository,
    router as messages_router,
)
from app.api.v1.squads import (
    get_squads_repository,
    router as squads_router,
)
from app.security.auth import InvalidAccessToken, get_access_token_verifier
from app.security.squad_access import SquadMembershipAuthorizer, get_squad_membership_authorizer

USER_A = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1")
USER_B = UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb2")
USER_C = UUID("cccccccc-cccc-cccc-cccc-ccccccccccc3")

SQUAD_A = "squad-a-private"
DIRECT_AB = "dm-ab-private"


class FakeTokenVerifier:
    def __init__(self, tokens: Mapping[str, UUID]) -> None:
        self.tokens = dict(tokens)

    def verify(self, access_token: str) -> UUID:
        if access_token not in self.tokens:
            raise InvalidAccessToken
        return self.tokens[access_token]


class FakeMembershipRepo:
    def __init__(self, rows: dict[tuple[str, str], dict[str, Any]]) -> None:
        self.rows = rows

    def get_membership(self, squad_id: str, user_id: str) -> Mapping[str, Any] | None:
        return self.rows.get((squad_id, user_id))


class FakeSquadsRepo:
    def __init__(self, squads: dict[str, dict[str, Any]], memberships: dict[tuple[str, str], dict[str, Any]]) -> None:
        self.squads = squads
        self.memberships = memberships

    def list_for_user(self, user_id: str) -> list[dict[str, Any]]:
        return [
            deepcopy(self.squads[sq_id])
            for (sq_id, uid) in self.memberships
            if uid == user_id and sq_id in self.squads
        ]

    def get_by_id(self, squad_id: str) -> dict[str, Any] | None:
        sq = self.squads.get(squad_id)
        return deepcopy(sq) if sq else None

    def create(self, squad_data: dict[str, Any], creator_id: str | None = None) -> dict[str, Any]:
        sq_id = squad_data.get("id") or "squad-new"
        row = {**squad_data, "id": sq_id, "owner_id": creator_id}
        self.squads[sq_id] = row
        if creator_id:
            self.memberships[(sq_id, creator_id)] = {
                "squad_id": sq_id,
                "user_id": creator_id,
                "role": "owner",
            }
        return deepcopy(row)

    def update(self, squad_id: str, update_data: dict[str, Any]) -> dict[str, Any] | None:
        if squad_id not in self.squads:
            return None
        self.squads[squad_id].update(update_data)
        return deepcopy(self.squads[squad_id])

    def delete(self, squad_id: str) -> None:
        self.squads.pop(squad_id, None)

    def get_members(self, squad_id: str) -> list[dict[str, Any]]:
        return [
            deepcopy(m)
            for (sq_id, _uid), m in self.memberships.items()
            if sq_id == squad_id
        ]


class FakeMessagesRepo:
    def __init__(self, messages: dict[str, dict[str, Any]]) -> None:
        self.messages = messages

    def fetch_messages(
        self,
        squad_id: str,
        user_id: str | None = None,
        limit: int = 40,
        before_cursor: str | None = None,
    ) -> list[dict[str, Any]]:
        return [deepcopy(m) for m in self.messages.values() if m["squad_id"] == squad_id][:limit]

    def get_by_id(self, message_id: str) -> dict[str, Any] | None:
        m = self.messages.get(message_id)
        return deepcopy(m) if m else None

    def update(self, message_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        if message_id not in self.messages:
            return None
        self.messages[message_id].update(updates)
        return deepcopy(self.messages[message_id])

    def toggle_reaction(self, message_id: str, user_id: str, emoji: str) -> dict[str, Any]:
        return {emoji: [user_id]}

    def delete_for_user(self, message_id: str, user_id: str) -> None:
        if message_id in self.messages:
            self.messages[message_id].setdefault("deleted_for", []).append(user_id)

    def delete_for_everyone(self, message_id: str) -> None:
        self.messages.pop(message_id, None)


class Stage9UserIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.memberships: dict[tuple[str, str], dict[str, Any]] = {
            (SQUAD_A, str(USER_A)): {"squad_id": SQUAD_A, "user_id": str(USER_A), "role": "owner"},
            (DIRECT_AB, str(USER_A)): {"squad_id": DIRECT_AB, "user_id": str(USER_A), "role": "member"},
            (DIRECT_AB, str(USER_B)): {"squad_id": DIRECT_AB, "user_id": str(USER_B), "role": "member"},
        }
        self.squads = {
            SQUAD_A: {"id": SQUAD_A, "title": "User A Private Squad", "type": "group", "owner_id": str(USER_A)},
            DIRECT_AB: {"id": DIRECT_AB, "title": "A & B Direct", "type": "direct", "owner_id": str(USER_A)},
        }
        self.messages = {
            "msg-a1": {"id": "msg-a1", "squad_id": SQUAD_A, "sender_id": str(USER_A), "text": "Secret squad A"},
            "msg-ab1": {"id": "msg-ab1", "squad_id": DIRECT_AB, "sender_id": str(USER_A), "text": "Secret DM A->B"},
        }

        squads_repo = FakeSquadsRepo(self.squads, self.memberships)
        msgs_repo = FakeMessagesRepo(self.messages)
        verifier = FakeTokenVerifier({"tok-a": USER_A, "tok-b": USER_B, "tok-c": USER_C})
        authorizer = SquadMembershipAuthorizer(FakeMembershipRepo(self.memberships))

        app = FastAPI()
        app.include_router(squads_router, prefix="/api/v1")
        app.include_router(messages_router, prefix="/api/v1")
        app.dependency_overrides[get_access_token_verifier] = lambda: verifier
        app.dependency_overrides[get_squad_membership_authorizer] = lambda: authorizer
        app.dependency_overrides[get_squads_repository] = lambda: squads_repo
        app.dependency_overrides[get_messages_repository] = lambda: msgs_repo
        self.client = TestClient(app)

    def test_1_user_a_sees_own_squads_and_user_b_does_not(self) -> None:
        res_a = self.client.get("/api/v1/squads", headers={"Authorization": "Bearer tok-a"})
        self.assertEqual(res_a.status_code, 200)
        ids_a = {s["id"] for s in res_a.json()["data"]}
        self.assertEqual(ids_a, {SQUAD_A, DIRECT_AB})

        res_b = self.client.get("/api/v1/squads", headers={"Authorization": "Bearer tok-b"})
        self.assertEqual(res_b.status_code, 200)
        ids_b = {s["id"] for s in res_b.json()["data"]}
        self.assertEqual(ids_b, {DIRECT_AB})
        self.assertNotIn(SQUAD_A, ids_b)

    def test_2_non_member_cannot_read_update_or_delete_squad_or_members(self) -> None:
        headers_b = {"Authorization": "Bearer tok-b"}
        self.assertEqual(self.client.get(f"/api/v1/squads/{SQUAD_A}", headers=headers_b).status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/squads/{SQUAD_A}/members", headers=headers_b).status_code, 404)
        self.assertEqual(
            self.client.patch(f"/api/v1/squads/{SQUAD_A}", headers=headers_b, json={"title": "Hacked"}).status_code,
            404,
        )
        self.assertEqual(self.client.delete(f"/api/v1/squads/{SQUAD_A}", headers=headers_b).status_code, 404)

    def test_3_member_can_access_messages_and_non_member_cannot(self) -> None:
        res_a = self.client.get(f"/api/v1/squads/{SQUAD_A}/messages", headers={"Authorization": "Bearer tok-a"})
        self.assertEqual(res_a.status_code, 200)
        self.assertEqual(len(res_a.json()["data"]), 1)

        headers_b = {"Authorization": "Bearer tok-b"}
        self.assertEqual(self.client.get(f"/api/v1/squads/{SQUAD_A}/messages", headers=headers_b).status_code, 404)
        self.assertEqual(
            self.client.patch("/api/v1/messages/msg-a1", headers=headers_b, json={"text": "Tampered"}).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/messages/msg-a1/reactions",
                headers=headers_b,
                json={"user_id": str(USER_B), "emoji": "👍"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.delete("/api/v1/messages/msg-a1?mode=everyone", headers=headers_b).status_code,
            404,
        )
        self.assertIn("msg-a1", self.messages)

    def test_4_direct_chat_isolated_to_participants_and_blocked_for_user_c(self) -> None:
        res_a = self.client.get(f"/api/v1/squads/{DIRECT_AB}/messages", headers={"Authorization": "Bearer tok-a"})
        res_b = self.client.get(f"/api/v1/squads/{DIRECT_AB}/messages", headers={"Authorization": "Bearer tok-b"})
        self.assertEqual(res_a.status_code, 200)
        self.assertEqual(res_b.status_code, 200)

        headers_c = {"Authorization": "Bearer tok-c"}
        self.assertEqual(self.client.get(f"/api/v1/squads/{DIRECT_AB}", headers=headers_c).status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/squads/{DIRECT_AB}/members", headers=headers_c).status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/squads/{DIRECT_AB}/messages", headers=headers_c).status_code, 404)
        self.assertEqual(self.client.delete("/api/v1/messages/msg-ab1?mode=everyone", headers=headers_c).status_code, 404)

    def test_5_spoofed_user_id_rejected_and_guessed_ids_fail_closed(self) -> None:
        headers_b = {"Authorization": "Bearer tok-b"}
        spoof_list = self.client.get(f"/api/v1/squads?user_id={USER_A}", headers=headers_b)
        self.assertEqual(spoof_list.status_code, 403)

        spoof_create = self.client.post(
            f"/api/v1/squads?creator_id={USER_A}",
            headers=headers_b,
            json={"id": "sq-spoof", "title": "Spoof", "type": "group", "owner_id": str(USER_A)},
        )
        self.assertEqual(spoof_create.status_code, 403)

        spoof_msgs = self.client.get(f"/api/v1/squads/{DIRECT_AB}/messages?user_id={USER_A}", headers=headers_b)
        self.assertEqual(spoof_msgs.status_code, 403)

        # Guessed unknown squad/message IDs never grant access
        self.assertEqual(self.client.get("/api/v1/squads/nonexistent-squad/messages", headers=headers_b).status_code, 404)
        self.assertEqual(self.client.delete("/api/v1/messages/nonexistent-msg?mode=everyone", headers=headers_b).status_code, 404)


if __name__ == "__main__":
    unittest.main()
