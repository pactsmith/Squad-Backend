from __future__ import annotations

import hashlib
import unittest
from copy import deepcopy
from typing import Any
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.squads import router as squads_router, get_squads_repository, get_profiles_repository
from app.api.v1.messages import router as messages_router, get_chat_processing_service, get_messages_repository
from app.db.repositories.squads_repo import (
    compute_canonical_direct_id,
    compute_legacy_direct_id,
    SquadsRepository,
)
from app.main import app as main_app
from app.security.auth import AuthenticatedPrincipal, get_authenticated_principal
from app.security.squad_access import (
    AuthorizedSquadContext,
    SquadMembershipAuthorizer,
    get_authorized_squad_context,
)


class TestDirectChatIdentityAndHealth(unittest.TestCase):
    def test_canonical_direct_id_participant_order_invariance(self) -> None:
        user_a = "f0c77f8b-08b0-4b9e-bd05-a6c9e6f4a1f2"
        user_b = "71ef3860-820c-4c27-a018-d9c8ac0917d1"

        id_ab = compute_canonical_direct_id(user_a, user_b)
        id_ba = compute_canonical_direct_id(user_b, user_a)

        self.assertEqual(id_ab, id_ba)
        self.assertTrue(id_ab.startswith("dm-"))
        self.assertEqual(len(id_ab), 3 + 24)

        # Expected SHA-256 slice
        sorted_pair = sorted([user_a, user_b])
        expected_digest = hashlib.sha256(f"{sorted_pair[0]}:{sorted_pair[1]}".encode("utf-8")).hexdigest()[:24]
        self.assertEqual(id_ab, f"dm-{expected_digest}")

    def test_legacy_direct_id_computation(self) -> None:
        user_a = "f0c77f8b-08b0-4b9e-bd05-a6c9e6f4a1f2"
        user_b = "71ef3860-820c-4c27-a018-d9c8ac0917d1"

        legacy_ab = compute_legacy_direct_id(user_a, user_b)
        legacy_ba = compute_legacy_direct_id(user_b, user_a)

        self.assertEqual(legacy_ab, legacy_ba)
        sorted_pair = sorted([user_a, user_b])
        self.assertEqual(legacy_ab, f"dm-{sorted_pair[0][:8]}-{sorted_pair[1][:8]}")

    def test_health_endpoint_reports_live_orchestrator_status(self) -> None:
        client = TestClient(main_app)
        res = client.get("/health")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["status"], "healthy")
        self.assertEqual(data["version"], "1.0.0")
        self.assertEqual(data["orchestrator_status"], "online")
        self.assertIn("tech-lead", data["supported_agents"])
        self.assertIn("qa-agent", data["supported_agents"])
        self.assertIn("product-mgr", data["supported_agents"])

    def test_legacy_dm_preservation_in_repository(self) -> None:
        """Verify that when a legacy DM already exists in DB, get_or_create_direct_chat returns it without duplicating."""
        user_a = "f0c77f8b-08b0-4b9e-bd05-a6c9e6f4a1f2"
        user_b = "71ef3860-820c-4c27-a018-d9c8ac0917d1"
        legacy_id = compute_legacy_direct_id(user_a, user_b)

        # Mock repository client
        storage: dict[str, dict[str, Any]] = {
            legacy_id: {
                "id": legacy_id,
                "title": "Legacy DM",
                "type": "direct",
                "owner_id": user_a,
            }
        }

        class FakeDirectClient:
            def from_(self, table: str) -> Any:
                class TableQuery:
                    def __init__(self, table_name: str) -> None:
                        self.table_name = table_name

                    def select(self, *args: Any) -> Any:
                        return self

                    def eq(self, col: str, val: Any) -> Any:
                        self.val = val
                        return self

                    def maybe_single(self) -> Any:
                        return self

                    def execute(self) -> Any:
                        from types import SimpleNamespace
                        row = storage.get(getattr(self, "val", None))
                        return SimpleNamespace(data=deepcopy(row) if row else None)

                return TableQuery(table)

        repo = SquadsRepository()
        repo.client = FakeDirectClient()

        # Resolving DM for (user_a, user_b) should detect the existing legacy DM and return it
        resolved_ab = repo.get_or_create_direct_chat(user_a, user_b)
        self.assertEqual(resolved_ab["id"], legacy_id)

        # Resolving DM for (user_b, user_a) should return the exact same legacy DM
        resolved_ba = repo.get_or_create_direct_chat(user_b, user_a)
        self.assertEqual(resolved_ba["id"], legacy_id)


if __name__ == "__main__":
    unittest.main()
