"""Offline mock tests for Step 7 IO layer (local replay, Supabase listener, and DRY_RUN writer)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import httpx
import pytest

from contracts.validator import validate_decision_input
from squad_loader import load_io

LocalScenarioSource = load_io("local_source").LocalScenarioSource
_listener_mod = load_io("supabase_listener")
SupabaseListener = _listener_mod.SupabaseListener
compute_backoff_delay = _listener_mod.compute_backoff_delay
_writer_mod = load_io("supabase_writer")
SupabaseWriter = _writer_mod.SupabaseWriter
WriteRefusedError = _writer_mod.WriteRefusedError
build_message_row = _writer_mod.build_message_row
make_deterministic_message_id = _writer_mod.make_deterministic_message_id

# Exact columns verified in migrations/002_create_messages_table.sql + 009
REAL_MESSAGES_COLUMNS = {
    "id",
    "squad_id",
    "sender_id",
    "sender_name",
    "role_title",
    "text",
    "type",
    "is_agent",
    "agent_id",
    "agent_type",
    "tool_used",
    "reactions",
    "reply_to",
    "created_at",
}


def test_local_scenario_source_replays_valid_decision_input(tmp_path: Path) -> None:
    scenario_file = tmp_path / "sample.json"
    scenario_file.write_text(
        json.dumps(
            {
                "squad_id": "sq-demo",
                "message": {
                    "id": "m-1",
                    "sender_id": "u1",
                    "sender_name": "Aarav",
                    "text": "Staging 502 error de raha hai",
                    "is_agent": False,
                    "created_at": "2026-11-26T00:00:00Z",
                },
                "recent": [],
            }
        ),
        encoding="utf-8",
    )
    turns = LocalScenarioSource(scenario_file).fetch_turns()
    assert len(turns) == 1
    validate_decision_input(turns[0])


def test_writer_defaults_to_dry_run_and_refuses_write_without_explicit_flag(caplog: pytest.LogCaptureFixture) -> None:
    called = False

    def fail_if_called(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(201, json=[])

    transport = httpx.MockTransport(fail_if_called)
    trigger = {"id": "msg-42", "sender_id": "u1", "sender_name": "Aarav", "is_agent": False}

    # 1. Default writer stays DRY_RUN=true and makes zero HTTP calls
    writer_default = SupabaseWriter(http_transport=transport)
    assert writer_default.dry_run is True
    with caplog.at_level(logging.INFO, logger="squadchat.io.writer"):
        res = writer_default.write_reply(
            squad_id="sq-1",
            agent_id="tech-lead",
            agent_name="Tech Lead",
            agent_role="Tech Lead",
            agent_type="suggest",
            text="Check nginx upstream logs",
            trigger_message=trigger,
        )
    assert res.dry_run is True and res.written is False
    assert called is False
    assert set(res.payload.keys()) == REAL_MESSAGES_COLUMNS
    assert "client_message_id" not in res.payload
    assert "depth" not in res.payload

    # 2. DRY_RUN=false WITHOUT ALLOW_SUPABASE_WRITE=true refuses write
    writer_no_flag = SupabaseWriter(dry_run=False, allow_write=False, http_transport=transport)
    with pytest.raises(WriteRefusedError):
        writer_no_flag.write_reply(
            squad_id="sq-1",
            agent_id="tech-lead",
            agent_name="Tech Lead",
            agent_role="Tech Lead",
            agent_type="suggest",
            text="Check nginx upstream logs",
            trigger_message=trigger,
        )
    assert called is False


def test_writer_idempotency_and_retry_with_explicit_opt_in() -> None:
    attempts = 0
    seen_ids: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        assert request.headers["prefer"] == "resolution=ignore-duplicates,return=representation"
        body = json.loads(request.read().decode("utf-8"))
        if attempts == 1:
            return httpx.Response(503, json={"error": "transient"})
        if body["id"] in seen_ids:
            return httpx.Response(201, json=[])
        seen_ids.add(body["id"])
        return httpx.Response(201, json=[body])

    writer = SupabaseWriter(
        dry_run=False,
        allow_write=True,
        supabase_url="https://mock.supabase.co",
        service_key="mock-service-key",
        http_transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    )
    trigger = {"id": "msg-99", "sender_id": "u1", "sender_name": "Priya", "is_agent": False}

    # First write retries past 503 and inserts
    res1 = writer.write_reply(
        squad_id="sq-1",
        agent_id="qa-agent",
        agent_name="QA Agent",
        agent_role="QA",
        agent_type="suggest",
        text="Verify staging login flow",
        trigger_message=trigger,
    )
    assert res1.written is True
    assert res1.duplicate is False
    assert attempts == 2

    # Second write with same trigger derives same deterministic id -> ignored as duplicate
    res2 = writer.write_reply(
        squad_id="sq-1",
        agent_id="qa-agent",
        agent_name="QA Agent",
        agent_role="QA",
        agent_type="suggest",
        text="Verify staging login flow",
        trigger_message=trigger,
    )
    assert res2.written is False
    assert res2.duplicate is True
    assert res1.message_id == res2.message_id == make_deterministic_message_id("qa-agent", "msg-99")


def test_supabase_listener_backoff_and_schema_mapping() -> None:
    assert compute_backoff_delay(0, base_sec=1.0) == 1.0
    assert compute_backoff_delay(3, base_sec=1.0, max_sec=5.0) == 5.0

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(502, text="bad gateway")
        return httpx.Response(
            200,
            json=[
                {
                    "id": "m-db-1",
                    "squad_id": "sq-1",
                    "sender_id": "u1",
                    "sender_name": "Aarav",
                    "role_title": "Engineer",
                    "text": "prod API 502 error aa raha hai",
                    "type": "message",
                    "is_agent": False,
                    "agent_id": None,
                    "agent_type": None,
                    "reactions": {},
                    "reply_to": None,
                    "created_at": "2026-11-26T00:05:00Z",
                }
            ],
        )

    sleeps: list[float] = []
    listener = SupabaseListener(
        squad_id="sq-1",
        supabase_url="https://mock.supabase.co",
        service_key="mock-service-key",
        http_transport=httpx.MockTransport(handler),
        sleep_fn=sleeps.append,
    )
    turns = listener.fetch_turns_with_backoff(max_retries=2, base_sec=1.0)
    assert len(turns) == 1
    assert sleeps == [1.0]
    validate_decision_input(turns[0])
    assert listener.last_seen_created_at == "2026-11-26T00:05:00Z"


def test_build_message_row_has_no_invented_columns() -> None:
    row = build_message_row(
        squad_id="sq-1",
        agent_id="product-mgr",
        agent_name="Product Manager",
        agent_role="PM",
        agent_type="reply",
        text="Confirm acceptance criteria first.",
        trigger_message={"id": "msg-5", "sender_id": "u2", "sender_name": "Rohan"},
    )
    assert set(row.keys()) == REAL_MESSAGES_COLUMNS


def test_local_scenario_source_flattens_scenarios_v1_and_main_replay_succeeds(tmp_path: Path) -> None:
    from main import main

    scenarios_file = Path(__file__).resolve().parent / "scenarios" / "scenarios_v1.json"
    source = LocalScenarioSource(scenarios_file)
    records = source.fetch_turn_records()
    turns = source.fetch_turns()

    # scenarios_v1.json has 16 scenarios with sc-12 having 2 turns -> 17 total turns
    assert len(records) == 17
    assert len(turns) == 17
    assert records[0].scenario_id == "sc-01-blocker-no-reply"
    assert records[0].expected is not None and records[0].expected["silenced"] is False
    assert records[-1].scenario_id == "sc-16-incident-payments-nahi-chal-raha"

    for turn in turns:
        validate_decision_input(turn)

    shadow_file = tmp_path / "replay_shadow.jsonl"
    lock_file = tmp_path / "replay.lock"
    rc = main(
        [
            "--replay",
            str(scenarios_file),
            "--shadow-log",
            str(shadow_file),
            "--lock-file",
            str(lock_file),
        ]
    )
    assert rc == 0
    lines = [json.loads(line) for line in shadow_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 17
