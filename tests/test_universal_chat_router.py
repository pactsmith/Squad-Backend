from __future__ import annotations

import sys
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.v1.messages import (
    get_chat_processing_service,
    get_messages_repository,
    router as messages_router,
)
from app.db.repositories.messages_repo import MessagesRepository
from app.security.auth import InvalidAccessToken, get_access_token_verifier
from app.security.squad_access import SquadMembershipAuthorizer, get_squad_membership_authorizer
from app.services.chat_processing_service import (
    ChatProcessingService,
    RepositoryConversationContextAdapter,
    RepositoryGroupConfigAdapter,
)

USER_A = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1")
USER_B = UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb2")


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


class FakeTableResult:
    def __init__(self, data: Any) -> None:
        self.data = data


class FakeRpcCall:
    def __init__(self, fn: Any) -> None:
        self._fn = fn

    def execute(self) -> FakeTableResult:
        return FakeTableResult(self._fn())


class FakeMessagesTable:
    def __init__(self, store: dict[str, list[dict[str, Any]]], table_name: str) -> None:
        self.store = store
        self.table_name = table_name
        self._op: str | None = None
        self._payload: Any = None
        self._filters: list[tuple[str, str, Any]] = []
        self._limit: int | None = None

    def select(self, _cols: str = "*") -> FakeMessagesTable:
        self._op = "select"
        return self

    def insert(self, payload: dict[str, Any]) -> FakeMessagesTable:
        self._op = "insert"
        self._payload = deepcopy(payload)
        return self

    def eq(self, col: str, val: Any) -> FakeMessagesTable:
        self._filters.append(("eq", col, val))
        return self

    def gt(self, col: str, val: Any) -> FakeMessagesTable:
        return self

    def lt(self, col: str, val: Any) -> FakeMessagesTable:
        return self

    def order(self, _col: str, desc: bool = False) -> FakeMessagesTable:
        return self

    def limit(self, n: int) -> FakeMessagesTable:
        self._limit = n
        return self

    def maybe_single(self) -> FakeMessagesTable:
        self._op = "maybe_single"
        return self

    def execute(self) -> FakeTableResult:
        rows = self.store.setdefault(self.table_name, [])
        if self._op == "insert":
            msg_id = self._payload.get("id")
            if any(r.get("id") == msg_id for r in rows):
                raise RuntimeError("23505 duplicate key value violates unique constraint messages_pkey")
            saved = deepcopy(self._payload)
            saved.setdefault("created_at", "2026-11-27T00:00:00+00:00")
            saved.setdefault("workflow_status", "completed")
            rows.append(saved)
            return FakeTableResult([deepcopy(saved)])

        matched = []
        for row in rows:
            ok = True
            for kind, col, val in self._filters:
                if kind == "eq" and row.get(col) != val:
                    ok = False
            if ok:
                matched.append(deepcopy(row))
        if self._limit is not None:
            matched = matched[: self._limit]
        if self._op == "maybe_single":
            return FakeTableResult(matched[0] if matched else None)
        return FakeTableResult(matched)


class FakeSupabaseClient:
    def __init__(self, squads: dict[str, dict[str, Any]]) -> None:
        self.now = datetime(2026, 11, 27, 0, 0, 0, tzinfo=timezone.utc)
        self.store: dict[str, list[dict[str, Any]]] = {
            "messages": [],
            "squad_members": [],
            "squad_agent_settings": [],
            "squads": list(squads.values()),
        }

    def from_(self, table_name: str) -> FakeMessagesTable:
        return FakeMessagesTable(self.store, table_name)

    def rpc(self, name: str, params: dict[str, Any]) -> FakeRpcCall:
        return FakeRpcCall(lambda: self._exec_rpc(name, params))

    def _exec_rpc(self, name: str, p: dict[str, Any]) -> Any:
        rows = self.store["messages"]
        if name == "claim_message_workflow":
            msg_id = p["p_id"]
            existing = next((r for r in rows if r["id"] == msg_id), None)
            lease_until = self.now + timedelta(seconds=p["p_lease_seconds"])
            if existing is None:
                is_msg = p["p_type"] == "message"
                row = {
                    "id": msg_id,
                    "squad_id": p["p_squad_id"],
                    "sender_id": p["p_sender_id"],
                    "sender_name": p["p_sender_name"],
                    "role_title": p["p_role_title"],
                    "text": p["p_text"],
                    "type": p["p_type"],
                    "is_agent": False,
                    "agent_id": None,
                    "reactions": {},
                    "reply_to": p["p_reply_to"],
                    "forwarded": p["p_forwarded"],
                    "created_at": self.now.isoformat(),
                    "workflow_status": "processing" if is_msg else "completed",
                    "workflow_claim_token": p["p_claim_token"] if is_msg else None,
                    "workflow_lease_until": lease_until if is_msg else None,
                    "workflow_attempts": 1 if is_msg else 0,
                    "workflow_retryable": False,
                    "workflow_error_class": None,
                    "workflow_error_code": None,
                }
                rows.append(row)
                return [{"outcome": "claimed", "message_row": deepcopy(row)}]

            if existing["squad_id"] != p["p_squad_id"] or existing["sender_id"] != p["p_sender_id"]:
                return [{"outcome": "conflict", "message_row": deepcopy(existing)}]

            can_reclaim = (
                existing.get("type", "message") == "message"
                and existing.get("workflow_attempts", 0) < p["p_max_attempts"]
                and (
                    existing.get("workflow_status") == "pending"
                    or (existing.get("workflow_status") == "failed" and existing.get("workflow_retryable") is True)
                    or (
                        existing.get("workflow_status") == "processing"
                        and existing.get("workflow_lease_until") is not None
                        and existing["workflow_lease_until"] <= self.now
                    )
                )
            )
            if can_reclaim:
                existing["workflow_status"] = "processing"
                existing["workflow_claim_token"] = p["p_claim_token"]
                existing["workflow_lease_until"] = lease_until
                existing["workflow_attempts"] = existing.get("workflow_attempts", 0) + 1
                existing["workflow_retryable"] = False
                existing["workflow_error_class"] = None
                existing["workflow_error_code"] = None
                return [{"outcome": "claimed", "message_row": deepcopy(existing)}]

            if existing.get("workflow_status") == "completed":
                return [{"outcome": "already_completed", "message_row": deepcopy(existing)}]
            if (
                existing.get("workflow_status") == "processing"
                and existing.get("workflow_lease_until") is not None
                and existing["workflow_lease_until"] > self.now
            ):
                return [{"outcome": "in_flight", "message_row": deepcopy(existing)}]
            if existing.get("workflow_status") == "failed" and not existing.get("workflow_retryable"):
                return [{"outcome": "non_retryable", "message_row": deepcopy(existing)}]
            return [{"outcome": "exhausted", "message_row": deepcopy(existing)}]

        if name == "renew_message_workflow_lease":
            existing = next((r for r in rows if r["id"] == p["p_id"]), None)
            if (
                existing is None
                or existing.get("workflow_status") != "processing"
                or existing.get("workflow_claim_token") != p["p_claim_token"]
                or existing.get("workflow_lease_until") is None
                or existing["workflow_lease_until"] <= self.now
            ):
                return False
            existing["workflow_lease_until"] = self.now + timedelta(seconds=p["p_lease_seconds"])
            return True

        if name == "persist_agent_reply_fenced":
            trig = next((r for r in rows if r["id"] == p["p_trigger_message_id"]), None)
            if (
                trig is None
                or trig.get("squad_id") != p["p_squad_id"]
                or trig.get("workflow_status") != "processing"
                or trig.get("workflow_claim_token") != p["p_claim_token"]
                or trig.get("workflow_lease_until") is None
                or trig["workflow_lease_until"] <= self.now
            ):
                return [{"persisted": False, "reason": "stale_or_expired_lease", "reply_row": None}]
            reply = next((r for r in rows if r["id"] == p["p_reply_id"]), None)
            if reply is None:
                reply = {
                    "id": p["p_reply_id"],
                    "squad_id": p["p_squad_id"],
                    "sender_id": p["p_sender_id"],
                    "sender_name": p["p_sender_name"],
                    "role_title": p["p_role_title"],
                    "text": p["p_text"],
                    "type": "message",
                    "is_agent": True,
                    "agent_id": p["p_agent_id"],
                    "agent_type": p["p_agent_type"],
                    "reactions": {},
                    "reply_to": p["p_reply_to"],
                    "created_at": self.now.isoformat(),
                    "workflow_status": "completed",
                }
                rows.append(reply)
            return [{"persisted": True, "reason": "persisted_or_existing", "reply_row": deepcopy(reply)}]

        if name == "finish_message_workflow":
            existing = next((r for r in rows if r["id"] == p["p_id"]), None)
            if (
                existing is None
                or existing.get("workflow_status") != "processing"
                or existing.get("workflow_claim_token") != p["p_claim_token"]
                or existing.get("workflow_lease_until") is None
                or existing["workflow_lease_until"] <= self.now
            ):
                return False
            existing["workflow_status"] = p["p_new_status"]
            existing["workflow_claim_token"] = None
            existing["workflow_lease_until"] = None
            existing["workflow_retryable"] = False if p["p_new_status"] == "completed" else bool(p["p_retryable"])
            existing["workflow_error_class"] = None if p["p_new_status"] == "completed" else p["p_error_class"]
            existing["workflow_error_code"] = None if p["p_new_status"] == "completed" else p["p_error_code"]
            return True

        raise AssertionError(f"Unknown RPC: {name}")


class FakeSquadsRepo:
    def __init__(self, squads: dict[str, dict[str, Any]], client: FakeSupabaseClient) -> None:
        self.squads = squads
        self.client = client

    def get_by_id(self, squad_id: str) -> dict[str, Any] | None:
        s = self.squads.get(squad_id)
        return deepcopy(s) if s is not None else None


class FakeAgent:
    def __init__(self, agent_id: str, name: str, role: str) -> None:
        self.profile = {"id": agent_id, "name": name, "role": role, "enabled": True}


class FakePipeline:
    def __init__(self, mode: str = "reply") -> None:
        self.mode = mode
        self.calls: list[dict[str, Any]] = []
        self.agents = {
            "tech-lead": FakeAgent("tech-lead", "Tech Lead", "Architecture & Reliability"),
            "qa-agent": FakeAgent("qa-agent", "QA Agent", "Testing & Verification"),
            "product-mgr": FakeAgent("product-mgr", "Product Manager", "Product Scope"),
        }

    def process_turn(self, payload: dict[str, Any], *, now: float | None = None, write_to_io: bool = False) -> dict[str, Any]:
        self.calls.append(deepcopy(payload))
        if self.mode == "raise":
            raise RuntimeError("simulated pipeline error")
        if self.mode == "invalid_result":
            return {"bad": "shape"}
        if self.mode == "silent" or not payload.get("agents"):
            return {
                "squad_id": payload["squad_id"],
                "message_id": payload["message"]["id"],
                "decisions": [],
                "replies": [],
                "silenced": True,
            }
        if self.mode == "multi_reply":
            return {
                "squad_id": payload["squad_id"],
                "message_id": payload["message"]["id"],
                "decisions": [
                    {
                        "agent": a["id"],
                        "mode": "reply",
                        "reason": "direct_mention",
                        "confidence": 0.9,
                        "urgency": 0.7,
                        "is_lead": idx == 0,
                        "intent": "incident_triage",
                    }
                    for idx, a in enumerate(payload["agents"])
                ],
                "replies": [
                    {
                        "agent": a["id"],
                        "mode": "reply",
                        "text": f"[{a['id']}] Checking {payload['message']['text']}",
                        "reply_to_message_id": payload["message"]["id"],
                    }
                    for a in payload["agents"]
                ],
                "silenced": False,
            }
        lead_id = payload["agents"][0]["id"]
        return {
            "squad_id": payload["squad_id"],
            "message_id": payload["message"]["id"],
            "decisions": [
                {
                    "agent": lead_id,
                    "mode": "reply",
                    "reason": "direct_mention",
                    "confidence": 0.9,
                    "urgency": 0.7,
                    "is_lead": True,
                    "intent": "incident_triage",
                }
            ],
            "replies": [
                {
                    "agent": lead_id,
                    "mode": "reply",
                    "text": f"[{lead_id}] Checking {payload['message']['text']}",
                    "reply_to_message_id": payload["message"]["id"],
                }
            ],
            "silenced": False,
        }


def _build_test_app(
    *,
    squads: dict[str, dict[str, Any]],
    pipeline_mode: str = "reply",
) -> tuple[TestClient, FakePipeline, FakeSupabaseClient]:
    client = FakeSupabaseClient(squads)
    msg_repo = MessagesRepository(client=client)
    squads_repo = FakeSquadsRepo(squads, client)
    pipeline = FakePipeline(mode=pipeline_mode)
    service = ChatProcessingService(
        group_config_repository=RepositoryGroupConfigAdapter(squads_repo),
        conversation_context_repository=RepositoryConversationContextAdapter(msg_repo),
        pipeline=pipeline,
        default_pipeline_settings={"silence_by_default": True, "max_replies_per_turn": 1},
    )

    verifier = FakeTokenVerifier({"token-a": USER_A, "token-b": USER_B})
    membership = FakeMembershipRepo(
        {
            ("sq-default", str(USER_A)): {"squad_id": "sq-default", "user_id": str(USER_A), "role": "owner"},
            ("sq-empty", str(USER_A)): {"squad_id": "sq-empty", "user_id": str(USER_A), "role": "member"},
            ("sq-legacy", str(USER_A)): {"squad_id": "sq-legacy", "user_id": str(USER_A), "role": "member"},
        }
    )

    app = FastAPI()
    app.include_router(messages_router, prefix="/api/v1")
    app.dependency_overrides[get_access_token_verifier] = lambda: verifier
    app.dependency_overrides[get_squad_membership_authorizer] = lambda: SquadMembershipAuthorizer(membership)
    app.dependency_overrides[get_messages_repository] = lambda: msg_repo
    app.dependency_overrides[get_chat_processing_service] = lambda: service

    return TestClient(app), pipeline, client


class UniversalChatRouterTests(unittest.TestCase):
    def test_unauthenticated_and_non_member_requests_are_rejected(self) -> None:
        tc, pipeline, _ = _build_test_app(
            squads={"sq-default": {"id": "sq-default", "permanent_agent_ids": ["tech-lead", "qa-agent"]}}
        )

        unauth = tc.post("/api/v1/squads/sq-default/messages", json={"id": "m-1", "text": "hello"})
        self.assertEqual(unauth.status_code, 401)

        non_member = tc.post(
            "/api/v1/squads/sq-default/messages",
            headers={"Authorization": "Bearer token-b"},
            json={"id": "m-2", "text": "hello"},
        )
        self.assertEqual(non_member.status_code, 404)
        self.assertEqual(pipeline.calls, [])

    def test_sender_derived_from_principal_and_agent_spoofing_rejected(self) -> None:
        tc, pipeline, _ = _build_test_app(
            squads={"sq-default": {"id": "sq-default", "permanent_agent_ids": ["tech-lead", "qa-agent"]}}
        )

        spoof = tc.post(
            "/api/v1/squads/sq-default/messages",
            headers={"Authorization": "Bearer token-a"},
            json={"id": "m-spoof", "text": "hello", "is_agent": True, "agent_id": "tech-lead"},
        )
        self.assertEqual(spoof.status_code, 403)
        self.assertEqual(pipeline.calls, [])

        res = tc.post(
            "/api/v1/squads/sq-default/messages",
            headers={"Authorization": "Bearer token-a"},
            json={
                "id": "m-auth",
                "sender_id": str(USER_B),
                "role_title": "SuperAdmin",
                "text": "@tech-lead check 502",
            },
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["user_message"]["sender_id"], str(USER_A))
        self.assertEqual(body["user_message"]["role_title"], "Squad Owner")
        self.assertEqual(len(pipeline.calls), 1)
        self.assertEqual(len(body["agent_replies"]), 1)
        self.assertEqual(body["agent_replies"][0]["agent_id"], "tech-lead")

    def test_duplicate_retry_reuses_id_without_reinvoking_workflow(self) -> None:
        tc, pipeline, client = _build_test_app(
            squads={"sq-default": {"id": "sq-default", "permanent_agent_ids": ["tech-lead", "qa-agent"]}}
        )

        first = tc.post(
            "/api/v1/squads/sq-default/messages",
            headers={"Authorization": "Bearer token-a"},
            json={"id": "m-retry-1", "text": "@tech-lead investigate"},
        )
        self.assertEqual(first.status_code, 200)
        self.assertFalse(first.json()["idempotent_replay"])
        self.assertEqual(len(pipeline.calls), 1)

        second = tc.post(
            "/api/v1/squads/sq-default/messages",
            headers={"Authorization": "Bearer token-a"},
            json={"id": "m-retry-1", "text": "@tech-lead investigate"},
        )
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.json()["idempotent_replay"])
        self.assertEqual(len(pipeline.calls), 1)
        self.assertEqual(len(second.json()["agent_replies"]), 1)
        self.assertEqual(len(client.store["messages"]), 2)

    def test_empty_agent_pool_and_error_classification_and_existing_message_default(self) -> None:
        tc_empty, pipeline_empty, client_empty = _build_test_app(
            squads={"sq-empty": {"id": "sq-empty", "permanent_agent_ids": []}}
        )
        res_empty = tc_empty.post(
            "/api/v1/squads/sq-empty/messages",
            headers={"Authorization": "Bearer token-a"},
            json={"id": "m-empty", "text": "hello"},
        )
        self.assertEqual(res_empty.status_code, 200)
        self.assertTrue(res_empty.json()["silenced"])
        self.assertEqual(res_empty.json()["agent_replies"], [])
        self.assertEqual(pipeline_empty.calls[0]["agents"], [])
        # Ordinary / non-workflow message insert defaults to completed
        ordinary = MessagesRepository(client=client_empty).create(
            {"id": "m-legacy-row", "squad_id": "sq-empty", "sender_id": str(USER_A), "text": "old"}
        )
        self.assertEqual(ordinary["workflow_status"], "completed")

        tc_bad, pipeline_bad, _ = _build_test_app(
            squads={"sq-legacy": {"id": "sq-legacy", "permanent_agent_ids": ["backend-eng"]}}
        )
        res_bad = tc_bad.post(
            "/api/v1/squads/sq-legacy/messages",
            headers={"Authorization": "Bearer token-a"},
            json={"id": "m-bad", "text": "hello"},
        )
        self.assertEqual(res_bad.status_code, 200)
        self.assertEqual(res_bad.json()["processing_status"], "failed")
        self.assertEqual(res_bad.json()["error_class"], "configuration")
        self.assertFalse(res_bad.json()["retryable"])
        self.assertEqual(res_bad.json()["error_code"], "unsupported_agent_configuration")
        self.assertEqual(pipeline_bad.calls, [])

        # Configuration failure is non-retryable on subsequent request
        res_bad_retry = tc_bad.post(
            "/api/v1/squads/sq-legacy/messages",
            headers={"Authorization": "Bearer token-a"},
            json={"id": "m-bad", "text": "hello"},
        )
        self.assertEqual(res_bad_retry.status_code, 200)
        self.assertTrue(res_bad_retry.json()["idempotent_replay"])
        self.assertFalse(res_bad_retry.json()["retryable"])
        self.assertEqual(pipeline_bad.calls, [])

        # Transient pipeline_error is retryable
        tc_fail, pipe_fail, _ = _build_test_app(
            squads={"sq-default": {"id": "sq-default", "permanent_agent_ids": ["tech-lead"]}},
            pipeline_mode="raise",
        )
        res_fail = tc_fail.post(
            "/api/v1/squads/sq-default/messages",
            headers={"Authorization": "Bearer token-a"},
            json={"id": "m-fail", "text": "hello"},
        )
        self.assertEqual(res_fail.status_code, 200)
        self.assertEqual(res_fail.json()["processing_status"], "failed")
        self.assertEqual(res_fail.json()["error_class"], "transient")
        self.assertTrue(res_fail.json()["retryable"])
        self.assertEqual(res_fail.json()["error_code"], "pipeline_error")
        pipe_fail.mode = "reply"
        res_retry_ok = tc_fail.post(
            "/api/v1/squads/sq-default/messages",
            headers={"Authorization": "Bearer token-a"},
            json={"id": "m-fail", "text": "hello"},
        )
        self.assertEqual(res_retry_ok.status_code, 200)
        self.assertEqual(res_retry_ok.json()["processing_status"], "completed")
        self.assertEqual(len(res_retry_ok.json()["agent_replies"]), 1)

        # Permanent invalid_pipeline_result is non-retryable
        tc_invalid, _, _ = _build_test_app(
            squads={"sq-default": {"id": "sq-default", "permanent_agent_ids": ["tech-lead"]}},
            pipeline_mode="invalid_result",
        )
        res_invalid = tc_invalid.post(
            "/api/v1/squads/sq-default/messages",
            headers={"Authorization": "Bearer token-a"},
            json={"id": "m-invalid", "text": "hello"},
        )
        self.assertEqual(res_invalid.status_code, 200)
        self.assertEqual(res_invalid.json()["processing_status"], "failed")
        self.assertEqual(res_invalid.json()["error_class"], "permanent")
        self.assertFalse(res_invalid.json()["retryable"])
        self.assertEqual(res_invalid.json()["error_code"], "invalid_pipeline_result")

    def test_multi_agent_replies_persisted_deterministically_and_replayed(self) -> None:
        tc, pipeline, client = _build_test_app(
            squads={"sq-default": {"id": "sq-default", "permanent_agent_ids": ["tech-lead", "qa-agent"]}},
            pipeline_mode="multi_reply",
        )

        first = tc.post(
            "/api/v1/squads/sq-default/messages",
            headers={"Authorization": "Bearer token-a"},
            json={"id": "m-multi-router", "text": "@tech-lead @qa-agent check 502"},
        )
        self.assertEqual(first.status_code, 200)
        body = first.json()
        self.assertEqual(body["processing_status"], "completed")
        self.assertEqual(
            [r["id"] for r in body["agent_replies"]],
            ["agent-tech-lead-m-multi-router", "agent-qa-agent-m-multi-router"],
        )
        self.assertEqual(len(pipeline.calls), 1)
        self.assertEqual(len(client.store["messages"]), 3)

        replay = tc.post(
            "/api/v1/squads/sq-default/messages",
            headers={"Authorization": "Bearer token-a"},
            json={"id": "m-multi-router", "text": "@tech-lead @qa-agent check 502"},
        )
        self.assertEqual(replay.status_code, 200)
        self.assertTrue(replay.json()["idempotent_replay"])
        self.assertEqual(len(pipeline.calls), 1)
        self.assertEqual(len(replay.json()["agent_replies"]), 2)


if __name__ == "__main__":
    unittest.main()
