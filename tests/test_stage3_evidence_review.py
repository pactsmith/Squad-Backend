from __future__ import annotations

import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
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


class _FakeVerifier:
    def verify(self, access_token: str) -> UUID:
        if access_token == "token-a":
            return USER_A
        raise InvalidAccessToken


class _FakeMembershipRepo:
    def get_membership(self, squad_id: str, user_id: str) -> Mapping[str, Any] | None:
        if squad_id == "sq-1" and user_id == str(USER_A):
            return {"squad_id": "sq-1", "user_id": str(USER_A), "role": "owner"}
        return None


class _ThreadSafeResult:
    def __init__(self, data: Any) -> None:
        self.data = data


class _ThreadSafeRpcCall:
    def __init__(self, fn: Any) -> None:
        self._fn = fn

    def execute(self) -> _ThreadSafeResult:
        return _ThreadSafeResult(self._fn())


class _ThreadSafeMessagesTable:
    def __init__(
        self,
        store: dict[str, list[dict[str, Any]]],
        lock: threading.Lock,
        table_name: str,
    ) -> None:
        self.store = store
        self.lock = lock
        self.table_name = table_name
        self._op: str | None = None
        self._filters: list[tuple[str, str, Any]] = []
        self._limit: int | None = None

    def select(self, _cols: str = "*") -> _ThreadSafeMessagesTable:
        self._op = "select"
        return self

    def eq(self, col: str, val: Any) -> _ThreadSafeMessagesTable:
        self._filters.append(("eq", col, val))
        return self

    def order(self, _col: str, desc: bool = False) -> _ThreadSafeMessagesTable:
        return self

    def limit(self, n: int) -> _ThreadSafeMessagesTable:
        self._limit = n
        return self

    def maybe_single(self) -> _ThreadSafeMessagesTable:
        self._op = "maybe_single"
        return self

    def execute(self) -> _ThreadSafeResult:
        with self.lock:
            rows = self.store.setdefault(self.table_name, [])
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
                return _ThreadSafeResult(matched[0] if matched else None)
            return _ThreadSafeResult(matched)


class _ThreadSafeClient:
    def __init__(self, *, fail_second_reply_once: bool = False) -> None:
        self.lock = threading.Lock()
        self.now = datetime(2026, 11, 27, 0, 0, 0, tzinfo=timezone.utc)
        self.fail_second_reply_once = fail_second_reply_once
        self._reply_insert_count = 0
        self.store: dict[str, list[dict[str, Any]]] = {
            "messages": [],
            "squad_agent_settings": [],
        }

    def advance_seconds(self, seconds: int) -> None:
        with self.lock:
            self.now = self.now + timedelta(seconds=seconds)

    def from_(self, table_name: str) -> _ThreadSafeMessagesTable:
        return _ThreadSafeMessagesTable(self.store, self.lock, table_name)

    def rpc(self, name: str, params: dict[str, Any]) -> _ThreadSafeRpcCall:
        return _ThreadSafeRpcCall(lambda: self._exec_rpc(name, params))

    def _exec_rpc(self, name: str, p: dict[str, Any]) -> Any:
        with self.lock:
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
                self._reply_insert_count += 1
                if self.fail_second_reply_once and self._reply_insert_count == 2:
                    self.fail_second_reply_once = False
                    raise RuntimeError("simulated transient partial reply failure")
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


class _FakeSquadsRepo:
    def __init__(self, client: _ThreadSafeClient) -> None:
        self.client = client

    def get_by_id(self, squad_id: str) -> dict[str, Any] | None:
        if squad_id == "sq-1":
            return {"id": "sq-1", "permanent_agent_ids": ["tech-lead", "qa-agent"], "governance": {}}
        return None


class _FakeAgent:
    def __init__(self, agent_id: str, name: str, role: str) -> None:
        self.profile = {"id": agent_id, "name": name, "role": role, "enabled": True}


class _InstrumentedPipeline:
    def __init__(
        self,
        *,
        entered_event: threading.Event | None = None,
        release_event: threading.Event | None = None,
        two_replies: bool = False,
        mode: str = "reply",
    ) -> None:
        self.entered_event = entered_event
        self.release_event = release_event
        self.two_replies = two_replies
        self.mode = mode
        self.lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []
        self.agents = {
            "tech-lead": _FakeAgent("tech-lead", "Tech Lead", "Architecture & Reliability"),
            "qa-agent": _FakeAgent("qa-agent", "QA Agent", "Testing & Verification"),
        }

    def process_turn(self, payload: dict[str, Any], *, now: float | None = None, write_to_io: bool = False) -> dict[str, Any]:
        with self.lock:
            self.calls.append(deepcopy(payload))
        if self.entered_event is not None:
            self.entered_event.set()
        if self.release_event is not None:
            self.release_event.wait(timeout=5.0)
        if self.mode == "raise":
            raise RuntimeError("simulated transient pipeline failure")
        replies = [
            {
                "agent": "tech-lead",
                "mode": "reply",
                "text": "Investigating production 502.",
                "reply_to_message_id": payload["message"]["id"],
            }
        ]
        decisions = [
            {
                "agent": "tech-lead",
                "mode": "reply",
                "reason": "direct_mention",
                "confidence": 0.9,
                "urgency": 0.7,
                "is_lead": True,
                "intent": "incident_triage",
            }
        ]
        if self.two_replies:
            replies.append(
                {
                    "agent": "qa-agent",
                    "mode": "suggest",
                    "text": "Checking regression suite.",
                    "reply_to_message_id": payload["message"]["id"],
                }
            )
            decisions.append(
                {
                    "agent": "qa-agent",
                    "mode": "suggest",
                    "reason": "supporting_qa",
                    "confidence": 0.8,
                    "urgency": 0.5,
                    "is_lead": False,
                    "intent": "incident_triage",
                }
            )
        return {
            "squad_id": payload["squad_id"],
            "message_id": payload["message"]["id"],
            "decisions": decisions,
            "replies": replies,
            "silenced": False,
        }


def _make_client(
    *,
    pipeline: _InstrumentedPipeline | None = None,
    fail_second_reply_once: bool = False,
) -> tuple[TestClient, _ThreadSafeClient, _InstrumentedPipeline, MessagesRepository]:
    db_client = _ThreadSafeClient(fail_second_reply_once=fail_second_reply_once)
    msg_repo = MessagesRepository(client=db_client)
    squads_repo = _FakeSquadsRepo(db_client)
    pipe = pipeline or _InstrumentedPipeline()
    service = ChatProcessingService(
        group_config_repository=RepositoryGroupConfigAdapter(squads_repo),
        conversation_context_repository=RepositoryConversationContextAdapter(msg_repo),
        pipeline=pipe,
        default_pipeline_settings={"silence_by_default": True, "max_replies_per_turn": 2},
    )

    app = FastAPI()
    app.include_router(messages_router, prefix="/api/v1")
    app.dependency_overrides[get_access_token_verifier] = lambda: _FakeVerifier()
    app.dependency_overrides[get_squad_membership_authorizer] = lambda: SquadMembershipAuthorizer(_FakeMembershipRepo())
    app.dependency_overrides[get_messages_repository] = lambda: msg_repo
    app.dependency_overrides[get_chat_processing_service] = lambda: service
    return TestClient(app), db_client, pipe, msg_repo


class Stage31DurableWorkflowTests(unittest.TestCase):
    def test_concurrent_duplicate_claims_only_one_active_claim(self) -> None:
        tc, db_client, pipe, _ = _make_client()
        barrier = threading.Barrier(2)

        def send_once() -> tuple[int, dict[str, Any]]:
            barrier.wait(timeout=5.0)
            res = tc.post(
                "/api/v1/squads/sq-1/messages",
                headers={"Authorization": "Bearer token-a"},
                json={"id": "m-concurrent-1", "text": "@tech-lead check 502"},
            )
            return res.status_code, res.json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(send_once)
            f2 = pool.submit(send_once)
            s1, r1 = f1.result(timeout=5.0)
            s2, r2 = f2.result(timeout=5.0)

        self.assertEqual(len(pipe.calls), 1)
        self.assertEqual(len([m for m in db_client.store["messages"] if not m["is_agent"]]), 1)
        self.assertEqual(len([m for m in db_client.store["messages"] if m["is_agent"]]), 1)
        self.assertIn({s1, s2}, [{200}, {200, 202}])
        self.assertEqual({r1["idempotent_replay"], r2["idempotent_replay"]}, {False, True})

    def test_in_flight_duplicate_returns_http_202_and_does_not_invoke_workflow(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        pipe = _InstrumentedPipeline(entered_event=entered, release_event=release)
        tc, db_client, _, _ = _make_client(pipeline=pipe)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first_future = pool.submit(
                lambda: tc.post(
                    "/api/v1/squads/sq-1/messages",
                    headers={"Authorization": "Bearer token-a"},
                    json={"id": "m-inflight-1", "text": "@tech-lead check 502"},
                )
            )
            self.assertTrue(entered.wait(timeout=5.0))

            second_res = tc.post(
                "/api/v1/squads/sq-1/messages",
                headers={"Authorization": "Bearer token-a"},
                json={"id": "m-inflight-1", "text": "@tech-lead check 502"},
            )
            release.set()
            first_res = first_future.result(timeout=5.0)

        self.assertEqual(len(pipe.calls), 1)
        self.assertEqual(first_res.status_code, 200)
        self.assertEqual(len(first_res.json()["agent_replies"]), 1)

        self.assertEqual(second_res.status_code, 202)
        second_body = second_res.json()
        self.assertTrue(second_body["idempotent_replay"])
        self.assertEqual(second_body["processing_status"], "processing")
        self.assertEqual(second_body["routing_status"], "in_progress")
        self.assertFalse(second_body["silenced"])
        self.assertEqual(second_body["agent_replies"], [])
        self.assertEqual(len([m for m in db_client.store["messages"] if m["is_agent"]]), 1)

    def test_lease_expiry_renewal_failure_stale_reply_and_finalization_fencing(self) -> None:
        _, db_client, _, msg_repo = _make_client()
        outcome, _ = msg_repo.claim_message_workflow(
            {"id": "m-fence-1", "squad_id": "sq-1", "sender_id": str(USER_A), "text": "hi", "type": "message"},
            claim_token="token-1",
            lease_seconds=60,
        )
        self.assertEqual(outcome, "claimed")

        # Advance clock past 60s lease expiry
        db_client.advance_seconds(61)

        # Expired claim cannot renew
        self.assertFalse(msg_repo.renew_message_workflow_lease("m-fence-1", claim_token="token-1", lease_seconds=60))

        # Stale/expired claim cannot persist reply or finalize
        persisted, reason, row = msg_repo.persist_agent_reply_fenced(
            trigger_message_id="m-fence-1",
            claim_token="token-1",
            reply_data={
                "id": "agent-tech-lead-m-fence-1",
                "squad_id": "sq-1",
                "sender_id": "tech-lead",
                "sender_name": "Tech Lead",
                "role_title": "Arch",
                "text": "stale reply",
                "agent_id": "tech-lead",
                "agent_type": "reply",
                "reply_to": {"id": "m-fence-1"},
            },
        )
        self.assertFalse(persisted)
        self.assertEqual(reason, "stale_or_expired_lease")
        self.assertIsNone(row)
        self.assertFalse(
            msg_repo.finish_message_workflow("m-fence-1", claim_token="token-1", new_status="completed")
        )

    def test_reclaim_race_and_renewal_failure_abort_in_router(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        pipe = _InstrumentedPipeline(entered_event=entered, release_event=release)
        tc, db_client, _, _ = _make_client(pipeline=pipe)

        with ThreadPoolExecutor(max_workers=2) as pool:
            worker_a = pool.submit(
                lambda: tc.post(
                    "/api/v1/squads/sq-1/messages",
                    headers={"Authorization": "Bearer token-a"},
                    json={"id": "m-race-1", "text": "@tech-lead check 502"},
                )
            )
            self.assertTrue(entered.wait(timeout=5.0))

            # Lease expires while Worker A is stalled; Worker B reclaims and finishes
            db_client.advance_seconds(61)
            entered.clear()
            release.set()
            worker_b_res = tc.post(
                "/api/v1/squads/sq-1/messages",
                headers={"Authorization": "Bearer token-a"},
                json={"id": "m-race-1", "text": "@tech-lead check 502"},
            )
            worker_a_res = worker_a.result(timeout=5.0)

        self.assertEqual(worker_b_res.status_code, 200)
        self.assertEqual(worker_b_res.json()["processing_status"], "completed")
        # Worker A lost lease during renewal and aborted without writing conflicting replies
        self.assertEqual(worker_a_res.status_code, 202)
        self.assertEqual(worker_a_res.json()["processing_status"], "processing")
        self.assertEqual(len([m for m in db_client.store["messages"] if m["is_agent"]]), 1)

    def test_partial_reply_persistence_recovery_does_not_duplicate_replies(self) -> None:
        pipe = _InstrumentedPipeline(two_replies=True)
        tc, db_client, _, _ = _make_client(pipeline=pipe, fail_second_reply_once=True)

        first = tc.post(
            "/api/v1/squads/sq-1/messages",
            headers={"Authorization": "Bearer token-a"},
            json={"id": "m-partial-1", "text": "@tech-lead check 502"},
        )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["processing_status"], "failed")
        self.assertTrue(first.json()["retryable"])
        self.assertEqual(first.json()["error_code"], "reply_persistence_error")
        self.assertEqual(len([m for m in db_client.store["messages"] if m["is_agent"]]), 1)

        second = tc.post(
            "/api/v1/squads/sq-1/messages",
            headers={"Authorization": "Bearer token-a"},
            json={"id": "m-partial-1", "text": "@tech-lead check 502"},
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["processing_status"], "completed")
        self.assertEqual(len(second.json()["agent_replies"]), 2)
        self.assertEqual(len([m for m in db_client.store["messages"] if m["is_agent"]]), 2)

    def test_maximum_five_attempts_enforced(self) -> None:
        pipe = _InstrumentedPipeline(mode="raise")
        tc, _, _, _ = _make_client(pipeline=pipe)

        for attempt in range(5):
            res = tc.post(
                "/api/v1/squads/sq-1/messages",
                headers={"Authorization": "Bearer token-a"},
                json={"id": "m-max-5", "text": "@tech-lead fail"},
            )
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["processing_status"], "failed")
            self.assertTrue(res.json()["retryable"])

        self.assertEqual(len(pipe.calls), 5)

        exhausted = tc.post(
            "/api/v1/squads/sq-1/messages",
            headers={"Authorization": "Bearer token-a"},
            json={"id": "m-max-5", "text": "@tech-lead fail"},
        )
        self.assertEqual(exhausted.status_code, 200)
        self.assertEqual(len(pipe.calls), 5)
        self.assertTrue(exhausted.json()["idempotent_replay"])
        self.assertFalse(exhausted.json()["retryable"])
        self.assertEqual(exhausted.json()["error_code"], "max_workflow_attempts_exceeded")


if __name__ == "__main__":
    unittest.main()
