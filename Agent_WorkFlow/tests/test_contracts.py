"""Unit tests for SquadChat decision_input and decision_output JSON Schema contracts."""

from __future__ import annotations

import copy
import pytest

from contracts.validator import (
    ContractValidationError,
    load_schema,
    validate_decision_input,
    validate_decision_output,
)
from main import evaluate_turn


def make_valid_input() -> dict:
    return {
        "squad_id": "squad-eng-1",
        "message": {
            "id": "msg-101",
            "squad_id": "squad-eng-1",
            "sender_id": "user-1",
            "sender_name": "Aarav",
            "role_title": "Backend Engineer",
            "text": "Staging deploy 502 de raha hai, koi check karega?",
            "type": "message",
            "is_agent": False,
            "agent_id": None,
            "agent_type": None,
            "reply_to": None,
            "mentions": [],
            "depth": 0,
            "created_at": "2026-11-26T00:00:00Z",
        },
        "recent": [
            {
                "id": "msg-100",
                "sender_id": "user-2",
                "sender_name": "Priya",
                "text": "PR merge kar diya",
                "is_agent": False,
                "created_at": "2026-11-25T23:58:00Z",
            }
        ],
        "agents": [
            {
                "id": "qa-agent",
                "name": "QA Agent",
                "role": "Testing, verification & edge cases",
                "enabled": True,
                "default_mode": "suggest",
                "triggers": ["bug", "502", "failing test", "blocker"],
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
            "allow_member_agent_invoking": True,
            "max_replies_per_turn": 1,
            "language_hint": "hinglish",
        },
    }


def make_valid_output() -> dict:
    return {
        "squad_id": "squad-eng-1",
        "message_id": "msg-101",
        "decisions": [
            {
                "agent": "qa-agent",
                "mode": "suggest",
                "reason": "Staging 502 blocker detected with no human response.",
                "confidence": 0.84,
                "urgency": "high",
                "is_lead": True,
                "wait_sec": 6.0,
                "intent": "blocker",
                "rule_hit": None,
            }
        ],
        "replies": [
            {
                "agent": "qa-agent",
                "mode": "suggest",
                "text": "Staging 502 logs aur recent PR diff check karna chahiye.",
                "reply_to_message_id": "msg-101",
                "reaction_emoji": None,
                "client_message_id": "agent-qa-agent-msg-101",
            }
        ],
        "silenced": False,
        "latency_ms": 12.4,
    }


def test_schemas_load_successfully() -> None:
    inp = load_schema("decision_input.json")
    out = load_schema("decision_output.json")
    assert inp["title"] == "SquadChat Agent Decision Input"
    assert out["title"] == "SquadChat Agent Decision Output"


def test_valid_decision_input_passes() -> None:
    validate_decision_input(make_valid_input())


def test_valid_decision_output_passes_for_all_allowed_modes() -> None:
    for mode in ("react", "suggest", "reply", "interrupt"):
        payload = make_valid_output()
        payload["decisions"][0]["mode"] = mode
        payload["replies"][0]["mode"] = mode
        validate_decision_output(payload)

    silence_payload = make_valid_output()
    silence_payload["decisions"][0]["mode"] = "none"
    silence_payload["replies"] = []
    silence_payload["silenced"] = True
    validate_decision_output(silence_payload)


def test_invalid_input_missing_required_fields_fails() -> None:
    for field in ("squad_id", "message", "recent", "agents", "settings"):
        bad = make_valid_input()
        del bad[field]
        with pytest.raises(ContractValidationError):
            validate_decision_input(bad)


def test_invalid_input_extra_property_or_bad_types_fail() -> None:
    bad_extra = make_valid_input()
    bad_extra["unexpected_field"] = 123
    with pytest.raises(ContractValidationError):
        validate_decision_input(bad_extra)

    bad_agent_conf = make_valid_input()
    bad_agent_conf["agents"][0]["min_confidence"] = 1.5
    with pytest.raises(ContractValidationError):
        validate_decision_input(bad_agent_conf)

    bad_mode = make_valid_input()
    bad_mode["agents"][0]["default_mode"] = "shout"
    with pytest.raises(ContractValidationError):
        validate_decision_input(bad_mode)


def test_invalid_output_bad_mode_urgency_or_reply_mode_none_fails() -> None:
    bad_mode = make_valid_output()
    bad_mode["decisions"][0]["mode"] = "whisper"
    with pytest.raises(ContractValidationError):
        validate_decision_output(bad_mode)

    bad_urgency = make_valid_output()
    bad_urgency["decisions"][0]["urgency"] = "extreme"
    with pytest.raises(ContractValidationError):
        validate_decision_output(bad_urgency)

    bad_reply_mode = make_valid_output()
    bad_reply_mode["replies"][0]["mode"] = "none"
    with pytest.raises(ContractValidationError):
        validate_decision_output(bad_reply_mode)

    bad_confidence = make_valid_output()
    bad_confidence["decisions"][0]["confidence"] = -0.1
    with pytest.raises(ContractValidationError):
        validate_decision_output(bad_confidence)

    bad_silenced = make_valid_output()
    bad_silenced["silenced"] = True
    with pytest.raises(ContractValidationError):
        validate_decision_output(bad_silenced)


def test_tightened_input_depth_and_datetime_checks() -> None:
    bad_depth = make_valid_input()
    bad_depth["settings"]["max_agent_depth"] = 2
    with pytest.raises(ContractValidationError):
        validate_decision_input(bad_depth)

    bad_dt = make_valid_input()
    bad_dt["message"]["created_at"] = "not-a-timestamp"
    with pytest.raises(ContractValidationError):
        validate_decision_input(bad_dt)

    naive_dt = make_valid_input()
    naive_dt["message"]["created_at"] = "2026-11-26T00:00:00"
    with pytest.raises(ContractValidationError):
        validate_decision_input(naive_dt)


def test_main_evaluate_turn_validates_and_silences_by_default() -> None:
    casual_payload = make_valid_input()
    casual_payload["message"]["id"] = "msg-casual-check"
    casual_payload["message"]["text"] = "haha friday force push lol"
    out_silent = evaluate_turn(casual_payload)
    assert out_silent["silenced"] is True
    assert out_silent["replies"] == []
    assert out_silent["decisions"][0]["mode"] == "none"

    out_blocker = evaluate_turn(make_valid_input())
    assert out_blocker["silenced"] is False
    assert len(out_blocker["replies"]) == 1
    assert out_blocker["replies"][0]["mode"] == "suggest"

    bad = make_valid_input()
    del bad["squad_id"]
    with pytest.raises(ContractValidationError):
        evaluate_turn(bad)
