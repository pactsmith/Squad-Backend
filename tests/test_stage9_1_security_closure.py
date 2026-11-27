from __future__ import annotations

import io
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

from app.api.v1.auth import (
    get_profiles_repository,
    router as auth_router,
)
from app.api.v1.squads import (
    get_profiles_repository as get_squad_profiles_repository,
    get_squads_repository,
    router as squads_router,
)
from app.api.v1.storage import (
    get_storage_client,
    router as storage_router,
)
from app.security.auth import InvalidAccessToken, get_access_token_verifier
from app.security.squad_access import SquadMembershipAuthorizer, get_squad_membership_authorizer

USER_A = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1")
USER_B = UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb2")
USER_C = UUID("cccccccc-cccc-cccc-cccc-ccccccccccc3")


class FakeTokenVerifier:
    def __init__(self, tokens: Mapping[str, UUID]) -> None:
        self.tokens = dict(tokens)

    def verify(self, access_token: str) -> UUID:
        if access_token not in self.tokens:
            raise InvalidAccessToken
        return self.tokens[access_token]


class FakeProfilesRepo:
    def __init__(self) -> None:
        self.profiles: dict[str, dict[str, Any]] = {
            str(USER_A): {
                "id": str(USER_A),
                "email": "alice@example.com",
                "username": "alice",
                "full_name": "Alice",
                "preferences": {"theme": "dark", "secret_note": "private"},
            },
            str(USER_B): {
                "id": str(USER_B),
                "email": "bob@example.com",
                "username": "bob",
                "full_name": "Bob",
                "preferences": {"theme": "light"},
            },
        }

    def get_by_id(self, user_id: str) -> dict[str, Any] | None:
        row = self.profiles.get(user_id)
        return deepcopy(row) if row else None

    def get_by_username_or_email(self, identifier: str) -> dict[str, Any] | None:
        clean = identifier.strip().lower().lstrip("@")
        for row in self.profiles.values():
            if row.get("username") == clean or row.get("email") == clean:
                return deepcopy(row)
        return None

    def search(self, query: str = "", exclude_user_id: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
        return [
            {k: v for k, v in row.items() if k != "preferences"}
            for uid, row in self.profiles.items()
            if uid != exclude_user_id
        ][:limit]

    def upsert(self, profile_data: dict[str, Any]) -> dict[str, Any]:
        uid = profile_data["id"]
        self.profiles[uid] = {**self.profiles.get(uid, {}), **profile_data}
        return deepcopy(self.profiles[uid])

    def update_preferences(self, user_id: str, preferences: dict[str, Any]) -> dict[str, Any]:
        self.profiles[user_id]["preferences"] = preferences
        return deepcopy(self.profiles[user_id])

    def update_presence(self, user_id: str, is_online: bool, last_seen_at: str | None = None) -> None:
        self.profiles[user_id]["is_online"] = is_online


class FakeBucket:
    def __init__(self) -> None:
        self.uploads: list[tuple[str, bytes, dict[str, Any]]] = []

    def upload(self, path: str, contents: bytes, file_options: dict[str, Any]) -> dict[str, Any]:
        self.uploads.append((path, contents, file_options))
        return {"path": path}

    def get_public_url(self, path: str) -> str:
        return f"https://storage.test/{path}"


class FakeStorage:
    def __init__(self) -> None:
        self.buckets = {"avatars": FakeBucket(), "attachments": FakeBucket()}

    def from_(self, bucket: str) -> FakeBucket:
        return self.buckets[bucket]


class FakeMembershipRepo:
    def __init__(self, rows: dict[tuple[str, str], dict[str, Any]]) -> None:
        self.rows = rows

    def get_membership(self, squad_id: str, user_id: str) -> Mapping[str, Any] | None:
        return self.rows.get((squad_id, user_id))


class FakeDirectSquadsRepo:
    def __init__(self, memberships: dict[tuple[str, str], dict[str, Any]]) -> None:
        self.squads: dict[str, dict[str, Any]] = {}
        self.memberships = memberships

    def get_by_id(self, squad_id: str) -> dict[str, Any] | None:
        row = self.squads.get(squad_id)
        return deepcopy(row) if row else None

    def get_or_create_direct_chat(
        self,
        initiating_user_id: str,
        target_user_id: str,
        target_title: str = "Direct Chat",
    ) -> dict[str, Any]:
        from app.db.repositories.squads_repo import compute_canonical_direct_id
        direct_id = compute_canonical_direct_id(initiating_user_id, target_user_id)
        if direct_id in self.squads:
            return deepcopy(self.squads[direct_id])
        row = {
            "id": direct_id,
            "title": target_title,
            "type": "direct",
            "owner_id": initiating_user_id,
        }
        self.squads[direct_id] = row
        sorted_ids = sorted([str(initiating_user_id), str(target_user_id)])
        self.memberships[(direct_id, sorted_ids[0])] = {"squad_id": direct_id, "user_id": sorted_ids[0], "role": "member"}
        self.memberships[(direct_id, sorted_ids[1])] = {"squad_id": direct_id, "user_id": sorted_ids[1], "role": "member"}
        return deepcopy(row)


class Stage91SecurityClosureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profiles_repo = FakeProfilesRepo()
        self.storage = FakeStorage()
        self.memberships: dict[tuple[str, str], dict[str, Any]] = {}
        self.squads_repo = FakeDirectSquadsRepo(self.memberships)
        verifier = FakeTokenVerifier({"tok-a": USER_A, "tok-b": USER_B, "tok-c": USER_C})
        authorizer = SquadMembershipAuthorizer(FakeMembershipRepo(self.memberships))

        app = FastAPI()
        app.include_router(auth_router, prefix="/api/v1")
        app.include_router(storage_router, prefix="/api/v1")
        app.include_router(squads_router, prefix="/api/v1")
        app.dependency_overrides[get_access_token_verifier] = lambda: verifier
        app.dependency_overrides[get_profiles_repository] = lambda: self.profiles_repo
        app.dependency_overrides[get_squad_profiles_repository] = lambda: self.profiles_repo
        app.dependency_overrides[get_squads_repository] = lambda: self.squads_repo
        app.dependency_overrides[get_squad_membership_authorizer] = lambda: authorizer
        app.dependency_overrides[get_storage_client] = lambda: self.storage
        self.client = TestClient(app)

    def test_auth_routes_require_token_and_reject_spoofed_user_id(self) -> None:
        self.assertEqual(self.client.post("/api/v1/auth/preferences", json={"preferences": {}}).status_code, 401)
        self.assertEqual(self.client.post("/api/v1/auth/presence", json={"user_id": str(USER_A), "is_online": True}).status_code, 401)
        self.assertEqual(self.client.post("/api/v1/auth/profiles/sync", json={"id": str(USER_A), "full_name": "X"}).status_code, 401)

        headers_b = {"Authorization": "Bearer tok-b"}
        self.assertEqual(
            self.client.post(f"/api/v1/auth/preferences?user_id={USER_A}", headers=headers_b, json={"preferences": {"hacked": True}}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post("/api/v1/auth/presence", headers=headers_b, json={"user_id": str(USER_A), "is_online": False}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post("/api/v1/auth/profiles/sync", headers=headers_b, json={"id": str(USER_A), "full_name": "Spoof"}).status_code,
            403,
        )

        # User B viewing User A's profile must not see private preferences
        prof_a = self.client.get(f"/api/v1/auth/profile/{USER_A}", headers=headers_b)
        self.assertEqual(prof_a.status_code, 200)
        self.assertNotIn("preferences", prof_a.json()["data"])

    def test_storage_upload_enforces_auth_bucket_mime_and_user_path(self) -> None:
        unauth = self.client.post(
            "/api/v1/storage/upload",
            files={"file": ("avatar.png", io.BytesIO(b"pngbytes"), "image/png")},
        )
        self.assertEqual(unauth.status_code, 401)

        headers_a = {"Authorization": "Bearer tok-a"}
        bad_bucket = self.client.post(
            "/api/v1/storage/upload",
            headers=headers_a,
            data={"bucket": "private-secrets"},
            files={"file": ("a.png", io.BytesIO(b"pngbytes"), "image/png")},
        )
        self.assertEqual(bad_bucket.status_code, 400)

        bad_mime = self.client.post(
            "/api/v1/storage/upload",
            headers=headers_a,
            data={"bucket": "avatars"},
            files={"file": ("xss.html", io.BytesIO(b"<script>"), "text/html")},
        )
        self.assertEqual(bad_mime.status_code, 400)

        cross_user_path = self.client.post(
            "/api/v1/storage/upload",
            headers=headers_a,
            data={"bucket": "avatars", "custom_path": f"{USER_B}/avatar.png"},
            files={"file": ("a.png", io.BytesIO(b"pngbytes"), "image/png")},
        )
        self.assertEqual(cross_user_path.status_code, 403)

        ok_res = self.client.post(
            "/api/v1/storage/upload",
            headers=headers_a,
            data={"bucket": "avatars"},
            files={"file": ("a.png", io.BytesIO(b"pngbytes"), "image/png")},
        )
        self.assertEqual(ok_res.status_code, 200)
        self.assertTrue(ok_res.json()["data"]["path"].startswith(f"{USER_A}/"))

    def test_server_side_direct_chat_creation_is_idempotent_and_blocks_third_party(self) -> None:
        self.assertEqual(
            self.client.post("/api/v1/squads/direct", json={"target_user_id": str(USER_B)}).status_code,
            401,
        )

        headers_a = {"Authorization": "Bearer tok-a"}
        headers_b = {"Authorization": "Bearer tok-b"}
        headers_c = {"Authorization": "Bearer tok-c"}

        self.assertEqual(
            self.client.post("/api/v1/squads/direct", headers=headers_a, json={"target_user_id": str(USER_A)}).status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/api/v1/squads/direct", headers=headers_a, json={"target_user_id": str(USER_C)}).status_code,
            404,
        )

        res1 = self.client.post("/api/v1/squads/direct", headers=headers_a, json={"target_user_id": str(USER_B)})
        res2 = self.client.post("/api/v1/squads/direct", headers=headers_b, json={"target_user_id": str(USER_A)})
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(res2.status_code, 200)
        direct_id = res1.json()["data"]["id"]
        self.assertEqual(direct_id, res2.json()["data"]["id"])

        # User C cannot access the direct chat
        self.assertEqual(self.client.get(f"/api/v1/squads/{direct_id}", headers=headers_c).status_code, 404)


if __name__ == "__main__":
    unittest.main()
