"""Offline mock tests for --live mode (listener, recent history, settings, runs, shadow logs, safety gates)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from contracts.validator import validate_decision_input
from main import (
    AgentServicePipeline,
    ProductionRefBlockedError,
    check_production_denylist,
    format_live_startup_banner,
    main,
    run_live_loop,
)
from orchestrator.cooldown import SingleInstanceLock
from squad_loader import load_io

_listener_mod = load_io("supabase_listener")
SupabaseListener = _listener_mod.SupabaseListener
apply_squad_agent_settings = _listener_mod.apply_squad_agent_settings
default_agent_configs = _listener_mod.default_agent_configs

_writer_mod = load_io("supabase_writer")
SupabaseWriter = _writer_mod.SupabaseWriter
WriteRefusedError = _writer_mod.WriteRefusedError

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


def test_production_denylist_blocks_host_and_ref_and_banner_hides_keys() -> None:
    with pytest.raises(ProductionRefBlockedError):
        check_production_denylist("https://prodref123.supabase.co", "prodref123")

    with pytest.raises(ProductionRefBlockedError):
        check_production_denylist("https://prodref123.supabase.co", "other,prodref123.supabase.co")

    host, ref = check_production_denylist("https://testref999.supabase.co", "prodref123")
    assert host == "testref999.supabase.co"
    assert ref == "testref999"

    banner = format_live_startup_banner(
        supabase_host=host,
        dry_run=True,
        allow_write=False,
        llm_provider="fake",
        fallback_order=("fake",),
        from_start=False,
        squad_ids=("sq-1", "sq-2"),
        recent_history_limit=15,
        poll_interval_sec=2.0,
    )
    assert "testref999.supabase.co" in banner
    assert "DRY_RUN              : true" in banner
    assert "ALLOW_SUPABASE_WRITE : false" in banner
    assert "llm_provider         : fake" in banner
    assert "service_role" not in banner.lower()
    assert "secret-key" not in banner.lower()


def test_main_live_refuses_production_ref_before_polling(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://prodref123.supabase.co")
    monkeypatch.setenv("PRODUCTION_PROJECT_REFS", "prodref123")
    lock_path = tmp_path / "live.lock"
    with pytest.raises(ProductionRefBlockedError):
        main(["--live", "--lock-file", str(lock_path), "--max-polls", "1"])
    assert not lock_path.exists()


def test_listener_start_from_now_squad_filter_skips_agents_and_fetches_recent() -> None:
    seen_queries: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        seen_queries.append(params)
        if params.get("order") == "created_at.desc":
            # Recent history query (descending from DB, reversed by listener)
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "m-2",
                        "squad_id": "sq-1",
                        "sender_id": "u1",
                        "sender_name": "Aarav",
                        "role_title": "Engineer",
                        "text": "Earlier human context",
                        "type": "message",
                        "is_agent": False,
                        "agent_id": None,
                        "agent_type": None,
                        "reactions": {},
                        "reply_to": None,
                        "created_at": "2026-11-26T00:05:00Z",
                    },
                    {
                        "id": "m-1",
                        "squad_id": "sq-1",
                        "sender_id": "tech-lead",
                        "sender_name": "Tech Lead",
                        "role_title": "Tech Lead",
                        "text": "Agent earlier context",
                        "type": "message",
                        "is_agent": True,
                        "agent_id": "tech-lead",
                        "agent_type": "reply",
                        "reactions": {},
                        "reply_to": None,
                        "created_at": "2026-11-26T00:04:00Z",
                    },
                ],
            )
        # Main poll query: includes one agent message and one human message
        return httpx.Response(
            200,
            json=[
                {
                    "id": "m-agent-skip",
                    "squad_id": "sq-1",
                    "sender_id": "tech-lead",
                    "sender_name": "Tech Lead",
                    "role_title": "Tech Lead",
                    "text": "Previous bot reply",
                    "type": "message",
                    "is_agent": True,
                    "agent_id": "tech-lead",
                    "agent_type": "reply",
                    "reactions": {},
                    "reply_to": None,
                    "created_at": "2026-11-26T00:06:00Z",
                },
                {
                    "id": "m-human-trigger",
                    "squad_id": "sq-1",
                    "sender_id": "u1",
                    "sender_name": "Aarav",
                    "role_title": "Engineer",
                    "text": "@tech-lead prod API 502 error aa raha hai",
                    "type": "message",
                    "is_agent": False,
                    "agent_id": None,
                    "agent_type": None,
                    "reactions": {},
                    "reply_to": None,
                    "created_at": "2026-11-26T00:07:00Z",
                },
            ],
        )

    # Default start_from_now=True sets last_seen_created_at to current UTC ISO
    listener_now = SupabaseListener(
        squad_ids=("sq-1", "sq-2"),
        supabase_url="https://testref.supabase.co",
        service_key="mock-key",
        start_from_now=True,
        fetch_recent_from_db=True,
        recent_history_limit=5,
        http_transport=httpx.MockTransport(handler),
    )
    assert listener_now.last_seen_created_at is not None

    # --from-start sets last_seen_created_at=None
    listener = SupabaseListener(
        squad_ids=("sq-1", "sq-2"),
        supabase_url="https://testref.supabase.co",
        service_key="mock-key",
        start_from_now=False,
        fetch_recent_from_db=True,
        recent_history_limit=5,
        http_transport=httpx.MockTransport(handler),
    )
    assert listener.last_seen_created_at is None
    turns = listener.poll_once()

    assert len(turns) == 1
    assert turns[0]["message"]["id"] == "m-human-trigger"
    assert listener.last_seen_created_at == "2026-11-26T00:07:00Z"
    assert [m["id"] for m in turns[0]["recent"]] == ["m-1", "m-2"]
    assert seen_queries[0]["squad_id"] == "in.(sq-1,sq-2)"
    validate_decision_input(turns[0])


def test_squad_agent_settings_applied_and_missing_table_logged_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 1. Verify settings mapping (silent disables, proactive tunes confidence & wait, overrides win)
    defaults = default_agent_configs()
    updated = apply_squad_agent_settings(
        defaults,
        [
            {"agent_id": "qa-agent", "enabled": False, "chattiness": "balanced"},
            {"agent_id": "product-mgr", "enabled": True, "chattiness": "silent"},
            {
                "agent_id": "tech-lead",
                "enabled": True,
                "chattiness": "proactive",
                "wait_before_speaking_sec": 1.5,
                "max_msgs_per_10min": 8,
                "cooldown_sec": 10.0,
            },
        ],
    )
    by_id = {a["id"]: a for a in updated}
    assert by_id["qa-agent"]["enabled"] is False
    assert by_id["product-mgr"]["enabled"] is False
    assert by_id["tech-lead"]["enabled"] is True
    assert by_id["tech-lead"]["min_confidence"] < 0.65
    assert by_id["tech-lead"]["wait_before_speaking_sec"] == 1.5
    assert by_id["tech-lead"]["max_msgs_per_10min"] == 8
    assert by_id["tech-lead"]["cooldown_sec"] == 10.0

    # 2. Verify missing table fallback logs once and caches missing state
    settings_requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal settings_requests
        if request.url.path.endswith("/squad_agent_settings"):
            settings_requests += 1
            return httpx.Response(
                404,
                json={"code": "PGRST205", "message": "Could not find the table 'public.squad_agent_settings'"},
            )
        return httpx.Response(200, json=[])

    listener = SupabaseListener(
        squad_id="sq-1",
        supabase_url="https://testref.supabase.co",
        service_key="mock-key",
        load_settings_from_db=True,
        http_transport=httpx.MockTransport(handler),
    )

    with caplog.at_level(logging.WARNING, logger="squadchat.io.listener"):
        rows1 = listener.fetch_squad_agent_settings("sq-1")
        rows2 = listener.fetch_squad_agent_settings("sq-1")

    assert rows1 == [] and rows2 == []
    assert settings_requests == 1
    warning_msgs = [r.message for r in caplog.records if "squad_agent_settings" in r.message]
    assert len(warning_msgs) == 1


def test_writer_agent_runs_shadow_logs_and_frontend_fields_respect_dry_run() -> None:
    posted: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.read().decode("utf-8"))
        posted.append((request.method, request.url.path, body))
        if request.url.path.endswith("/messages"):
            return httpx.Response(201, json=[body])
        return httpx.Response(201, json=[body])

    # 1. DRY_RUN=true makes zero HTTP calls
    dry_writer = SupabaseWriter(dry_run=True, http_transport=httpx.MockTransport(handler))
    dry_run_res = dry_writer.create_agent_run(
        squad_id="sq-1",
        trigger_message_id="m-1",
        agent_id="tech-lead",
        mode="reply",
    )
    dry_shadow_res = dry_writer.write_shadow_log(
        message_id="m-1",
        squad_id="sq-1",
        message_text="Sensitive secret raw message",
        intent="blocker",
        scores={"confidence": 0.9},
        chosen_mode="reply",
        agent_id="tech-lead",
        reason="prod_502",
        latency_ms=4.5,
    )
    assert dry_run_res.dry_run is True and dry_run_res.written is False
    assert dry_shadow_res.dry_run is True and dry_shadow_res.written is False
    assert "text" not in dry_shadow_res.payload
    assert len(dry_shadow_res.payload["text_hash"]) == 64
    assert posted == []

    # 2. DRY_RUN=false without ALLOW_SUPABASE_WRITE=true refuses writes
    refused = SupabaseWriter(dry_run=False, allow_write=False, http_transport=httpx.MockTransport(handler))
    with pytest.raises(WriteRefusedError):
        refused.create_agent_run(squad_id="sq-1", trigger_message_id="m-1", agent_id="tech-lead", mode="reply")
    with pytest.raises(WriteRefusedError):
        refused.write_shadow_log(
            message_id="m-1",
            squad_id="sq-1",
            message_text="hi",
            intent="casual",
            scores={},
            chosen_mode="none",
            agent_id=None,
            reason="silenced",
            latency_ms=1.0,
        )

    # 3. Full live pipeline writes queued -> thinking -> replied, frontend message fields, and shadow_log
    live_writer = SupabaseWriter(
        dry_run=False,
        allow_write=True,
        supabase_url="https://testref.supabase.co",
        service_key="mock-key",
        http_transport=httpx.MockTransport(handler),
    )
    pipeline = AgentServicePipeline(writer=live_writer)
    turn = {
        "squad_id": "sq-1",
        "message": {
            "id": "m-prod-502",
            "squad_id": "sq-1",
            "sender_id": "u1",
            "sender_name": "Aarav",
            "text": "@tech-lead prod API 502 error aa raha hai",
            "is_agent": False,
            "created_at": "2026-11-26T10:00:00Z",
        },
        "recent": [],
        "agents": default_agent_configs(),
        "settings": {"silence_by_default": True, "max_agent_depth": 1, "wait_before_speaking_sec": 0},
    }
    out = pipeline.process_turn(turn, write_to_io=True)
    assert out["silenced"] is False

    # Verify HTTP sequence: agent_runs POST(queued) -> PATCH(thinking) -> messages POST -> agent_runs PATCH(replied) -> shadow_logs POST
    assert [p[1] for p in posted] == [
        "/rest/v1/agent_runs",
        "/rest/v1/agent_runs",
        "/rest/v1/messages",
        "/rest/v1/agent_runs",
        "/rest/v1/agent_decision_shadow_logs",
    ]
    assert posted[0][2]["status"] == "queued"
    assert posted[1][2]["status"] == "thinking"
    msg_row = posted[2][2]
    assert set(msg_row.keys()) == REAL_MESSAGES_COLUMNS
    assert msg_row["is_agent"] is True
    assert msg_row["agent_id"] == "tech-lead"
    assert msg_row["sender_id"] == "tech-lead"
    assert msg_row["sender_name"] == "Tech Lead"
    assert msg_row["agent_type"] == "reply"
    assert msg_row["id"] == "agent-tech-lead-m-prod-502"
    assert posted[3][2]["status"] == "replied"
    assert posted[3][2]["reply_message_id"] == "agent-tech-lead-m-prod-502"
    shadow_row = posted[4][2]
    assert "text" not in shadow_row
    assert shadow_row["run_id"] == posted[0][2]["id"]


def test_live_loop_wait_cancel_and_ctrl_c_releases_lock(tmp_path: Path) -> None:
    # 1. Human answers during wait_before_speaking window -> cancelled run, no reply posted
    posted_paths: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method in ("POST", "PATCH"):
            body = json.loads(request.read().decode("utf-8"))
            posted_paths.append((request.url.path, body))
            return httpx.Response(201, json=[body])

        params = dict(request.url.params)
        if request.url.path.endswith("/squad_agent_settings"):
            return httpx.Response(200, json=[])
        if params.get("order") == "created_at.desc":
            return httpx.Response(200, json=[])
        if params.get("created_at", "").startswith("gt.2026-11-26T10:00:00Z"):
            # Human answered during wait!
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "m-human-answer",
                        "squad_id": "sq-1",
                        "sender_id": "u2",
                        "sender_name": "Priya",
                        "role_title": "SRE",
                        "text": "Fixed, nginx upstream restarted and healthy now.",
                        "type": "message",
                        "is_agent": False,
                        "agent_id": None,
                        "agent_type": None,
                        "reactions": {},
                        "reply_to": None,
                        "created_at": "2026-11-26T10:00:03Z",
                    }
                ],
            )
        return httpx.Response(
            200,
            json=[
                {
                    "id": "m-open-q",
                    "squad_id": "sq-1",
                    "sender_id": "u1",
                    "sender_name": "Aarav",
                    "role_title": "Engineer",
                    "text": "How do we rollback the staging migration?",
                    "type": "message",
                    "is_agent": False,
                    "agent_id": None,
                    "agent_type": None,
                    "reactions": {},
                    "reply_to": None,
                    "created_at": "2026-11-26T10:00:00Z",
                }
            ],
        )

    transport = httpx.MockTransport(handler)
    listener = SupabaseListener(
        squad_id="sq-1",
        supabase_url="https://testref.supabase.co",
        service_key="mock-key",
        fetch_recent_from_db=True,
        load_settings_from_db=True,
        http_transport=transport,
    )
    writer = SupabaseWriter(
        dry_run=False,
        allow_write=True,
        supabase_url="https://testref.supabase.co",
        service_key="mock-key",
        http_transport=transport,
    )
    pipeline = AgentServicePipeline(writer=writer)
    printed: list[str] = []

    async def instant_sleep(_: float) -> None:
        return None

    summary = run_live_loop(
        listener=listener,
        pipeline=pipeline,
        show_replies=True,
        from_start=True,
        max_polls=1,
        sleep_fn=lambda _: None,
        wait_sleep_fn=instant_sleep,
        print_fn=printed.append,
    )
    assert summary["turns"] == 1
    assert summary["silenced"] == 1
    assert summary["replies"] == 0
    assert any("testref.supabase.co" in line for line in printed)
    assert any("(silent)" in line for line in printed)
    # Cancelled agent_run recorded, no message posted
    assert not any(p[0].endswith("/messages") for p in posted_paths)
    assert any(p[0].endswith("/agent_runs") and p[1].get("status") == "cancelled" for p in posted_paths)

    # 2. KeyboardInterrupt (Ctrl+C) releases SingleInstanceLock cleanly
    lock_file = tmp_path / "ctrlc.lock"

    def interrupt_sleep(_: float) -> None:
        raise KeyboardInterrupt()

    listener_ctrlc = SupabaseListener(
        squad_id="sq-1",
        supabase_url="https://testref.supabase.co",
        service_key="mock-key",
        http_transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=[])),
    )
    with SingleInstanceLock(lock_file):
        assert lock_file.exists()
        run_live_loop(
            listener=listener_ctrlc,
            pipeline=AgentServicePipeline(writer=SupabaseWriter(dry_run=True)),
            sleep_fn=interrupt_sleep,
            print_fn=lambda _: None,
        )
    assert not lock_file.exists()
