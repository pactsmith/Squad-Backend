"""Offline tests for Step 8 shadow logging, proposed migration DDL, and end-to-end main pipeline."""

from __future__ import annotations

import json
from pathlib import Path

from main import AgentServicePipeline, main
from orchestrator.embeddings import FakeEmbedder
from squad_loader import load_logging

_shadow_mod = load_logging("shadow_log")
ShadowLogger = _shadow_mod.ShadowLogger
hash_message_text = _shadow_mod.hash_message_text

BASE_DIR = Path(__file__).resolve().parent.parent


def test_shadow_logger_hashes_text_by_default_and_writes_jsonl(tmp_path: Path) -> None:
    log_path = tmp_path / "decisions.jsonl"
    secret_text = "Staging password reset endpoint returning 502 error"
    logger = ShadowLogger(log_path=log_path)
    assert logger.include_text is False

    entry = logger.log_decision(
        message_id="msg-1",
        squad_id="sq-1",
        message_text=secret_text,
        intent="blocker",
        scores={"blocker": 0.91},
        chosen_mode="suggest",
        agent="tech-lead",
        reason="rule=blocker",
        latency_ms=4.2,
    )
    assert entry["text_hash"] == hash_message_text(secret_text)
    assert "text" not in entry

    raw_line = log_path.read_text(encoding="utf-8").strip()
    parsed = json.loads(raw_line)
    assert parsed["message_id"] == "msg-1"
    assert parsed["squad_id"] == "sq-1"
    assert parsed["chosen_mode"] == "suggest"
    assert secret_text not in raw_line


def test_shadow_logger_includes_text_only_when_explicitly_enabled(tmp_path: Path) -> None:
    log_path = tmp_path / "decisions_text.jsonl"
    logger = ShadowLogger(log_path=log_path, include_text=True)
    entry = logger.log_decision(
        message_id="msg-2",
        squad_id="sq-1",
        message_text="kya retry 3 rakhein ya 5?",
        intent="open_question",
        scores={"open_question": 0.90},
        chosen_mode="suggest",
        agent="tech-lead",
        reason="rule=open_question",
        latency_ms=3.1,
    )
    assert entry["text"] == "kya retry 3 rakhein ya 5?"


def test_proposed_migration_sql_exists_and_is_not_empty() -> None:
    sql_path = BASE_DIR / "proposed_migrations" / "012_create_agent_shadow_logs.sql"
    assert sql_path.is_file()
    sql = sql_path.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS public.agent_decision_shadow_logs" in sql
    assert "text_hash TEXT NOT NULL" in sql
    assert "ENABLE ROW LEVEL SECURITY" in sql


def test_end_to_end_pipeline_and_cli_replay_offline(tmp_path: Path) -> None:
    scenario_file = tmp_path / "scenario.json"
    shadow_file = tmp_path / "shadow.jsonl"
    lock_file = tmp_path / "cli.lock"

    scenario_file.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "squad_id": "sq-e2e",
                        "message": {
                            "id": "m-joke",
                            "sender_id": "u1",
                            "sender_name": "Aarav",
                            "text": "haha Friday force push mazak tha lol",
                            "is_agent": False,
                            "created_at": "2026-11-26T00:00:00Z",
                        },
                        "recent": [],
                    },
                    {
                        "squad_id": "sq-e2e",
                        "message": {
                            "id": "m-blk",
                            "sender_id": "u2",
                            "sender_name": "Priya",
                            "text": "@tech-lead prod database 502 error de raha hai",
                            "is_agent": False,
                            "created_at": "2026-11-26T00:01:00Z",
                        },
                        "recent": [],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    rc = main(
        [
            "--replay",
            str(scenario_file),
            "--shadow-log",
            str(shadow_file),
            "--lock-file",
            str(lock_file),
        ]
    )
    assert rc == 0
    assert not lock_file.exists()

    lines = [json.loads(line) for line in shadow_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[0]["chosen_mode"] == "none"
    assert lines[1]["chosen_mode"] == "reply"
    assert lines[1]["agent"] == "tech-lead"
    assert "text" not in lines[1]

    # Direct pipeline check with FakeEmbedder confirms reply text generated and validated
    pipe = AgentServicePipeline(embedder=FakeEmbedder(), shadow_logger=ShadowLogger(log_path=tmp_path / "s2.jsonl"))
    res = pipe.process_turn(
        {
            "squad_id": "sq-e2e",
            "message": {
                "id": "m-direct",
                "sender_id": "u2",
                "sender_name": "Priya",
                "text": "@qa-agent staging regression fail ho raha hai",
                "is_agent": False,
                "created_at": "2026-11-26T00:02:00Z",
            },
            "recent": [],
            "agents": [
                {
                    "id": "qa-agent",
                    "name": "QA Agent",
                    "role": "Testing & edge cases",
                    "enabled": True,
                    "default_mode": "suggest",
                    "triggers": ["regression", "staging", "fail"],
                    "max_msgs_per_10min": 4,
                    "cooldown_sec": 30,
                    "min_confidence": 0.65,
                    "wait_before_speaking_sec": 6,
                    "verbosity": "concise",
                }
            ],
            "settings": {
                "silence_by_default": True,
                "max_agent_depth": 1,
                "wait_before_speaking_sec": 6,
            },
        }
    )
    assert res["silenced"] is False
    assert len(res["replies"]) == 1
    assert res["replies"][0]["agent"] == "qa-agent"
    assert res["replies"][0]["mode"] == "reply"


def test_main_replay_show_replies_prints_console_only(
    tmp_path: Path,
    capsys,
    caplog,
) -> None:
    import logging

    scenarios_file = BASE_DIR / "tests" / "scenarios" / "scenarios_v1.json"
    shadow_file = tmp_path / "show_replies_shadow.jsonl"
    lock_file = tmp_path / "show_replies.lock"

    with caplog.at_level(logging.INFO):
        rc = main(
            [
                "--replay",
                str(scenarios_file),
                "--shadow-log",
                str(shadow_file),
                "--lock-file",
                str(lock_file),
                "--show-replies",
            ]
        )
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "Active LLM provider: fake" in stdout
    assert "[sc-01-blocker-no-reply]" in stdout
    assert "decision: mode=suggest agent=tech-lead" in stdout
    assert "[sc-02-joke-between-humans]" in stdout
    assert "reply   : (silent)" in stdout

    # Message chat text must NOT appear in INFO logs
    info_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "Production checkout gateway 502 bad gateway" not in info_logs
    assert "bhai friday shaam ko prod deploy mazak" not in info_logs
