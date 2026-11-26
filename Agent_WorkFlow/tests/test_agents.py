"""Unit tests for Step 6 specialist agents, prompts, profiles, and read-only tools."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agents.base import AGENTS_DIR
from agents.product import ProductAgent
from agents.qa import QAAgent
from agents.techlead import TechLeadAgent
from llm.client import LLMClient
from tools.github_tool import register_github_read_only_tools
from tools.mcp_client import MCPClientStub, register_mcp_read_only_tools
from tools.registry import DestructiveToolError, ToolRegistry, ToolSpec


def test_agent_ids_match_domains_and_prompts_contain_required_rules() -> None:
    expected = {
        "tech_lead": "tech-lead",
        "qa": "qa-agent",
        "product": "product-mgr",
    }
    for stem, aid in expected.items():
        profile = json.loads((AGENTS_DIR / "profiles" / f"{stem}.json").read_text(encoding="utf-8"))
        domain = json.loads((AGENTS_DIR / "domains" / f"{stem}.json").read_text(encoding="utf-8"))
        prompt = (AGENTS_DIR / "prompts" / f"{stem}.md").read_text(encoding="utf-8").lower()

        assert profile["id"] == aid
        assert domain["agent_id"] == aid
        assert "pass" in prompt
        assert "joke" in prompt
        assert "hinglish" in prompt


def test_mode_and_verbosity_change_output_length_and_instruction() -> None:
    msg = {
        "id": "m-1",
        "sender_id": "u1",
        "sender_name": "Aarav",
        "text": "Staging payment gateway 502 error aa raha hai",
        "is_agent": False,
        "created_at": "2026-11-26T00:00:00Z",
    }

    tl_suggest = TechLeadAgent(llm_client=LLMClient(provider="fake"))
    resp_suggest = tl_suggest.respond(
        msg,
        [],
        {"agent": "tech-lead", "mode": "suggest", "reason": "blocker", "urgency": "high"},
    )
    assert resp_suggest.passed is False
    assert "1-2 lines" in tl_suggest.build_system_prompt({"mode": "suggest", "reason": "b", "urgency": "high"})

    tl_reply = TechLeadAgent(llm_client=LLMClient(provider="fake"), profile_overrides={"verbosity": "detailed"})
    resp_reply = tl_reply.respond(
        msg,
        [],
        {"agent": "tech-lead", "mode": "reply", "reason": "explicit_mention", "urgency": "high"},
    )
    assert resp_reply.passed is False
    assert len(resp_reply.text) > len(resp_suggest.text)
    assert resp_reply.text.count("\n") > resp_suggest.text.count("\n")

    tl_react = TechLeadAgent(llm_client=LLMClient(provider="fake"))
    resp_react = tl_react.respond(
        msg,
        [],
        {"agent": "tech-lead", "mode": "react", "reason": "ack", "urgency": "low"},
    )
    assert resp_react.reaction_emoji == "👀"


def test_agents_support_pass_on_out_of_domain_or_joke() -> None:
    qa = QAAgent(llm_client=LLMClient(provider="fake"))
    pm = ProductAgent(llm_client=LLMClient(provider="fake"))

    joke_msg = {
        "id": "m-j",
        "sender_id": "u1",
        "sender_name": "Rohan",
        "text": "haha Friday night deploy joke lol [PASS_TEST]",
        "is_agent": False,
        "created_at": "2026-11-26T00:00:00Z",
    }
    res_qa = qa.respond(joke_msg, [], {"agent": "qa-agent", "mode": "suggest", "reason": "test", "urgency": "low"})
    assert res_qa.passed is True
    assert res_qa.text == "pass"

    res_pm = pm.respond(
        {"id": "m-c", "sender_id": "u1", "sender_name": "Rohan", "text": "chai break lete hain", "is_agent": False, "created_at": "2026-11-26T00:00:00Z"},
        [],
        {"agent": "product-mgr", "mode": "suggest", "reason": "test", "urgency": "low"},
    )
    assert res_pm.passed is True


def test_read_only_tools_and_destructive_action_rejection() -> None:
    reg = ToolRegistry()
    register_github_read_only_tools(reg)
    register_mcp_read_only_tools(reg)

    pr_res = reg.execute("github_list_open_prs", {"repo": "pactsmith/Squad"})
    assert pr_res["stub"] is True and pr_res["read_only"] is True

    mcp_res = reg.execute("mcp_get_service_health", {})
    assert mcp_res["stub"] is True and mcp_res["read_only"] is True

    with pytest.raises(DestructiveToolError):
        reg.register(ToolSpec(name="github_merge_pr", description="bad", read_only=False, handler=lambda _: {}))

    with pytest.raises(DestructiveToolError):
        reg.execute("delete_database_rows", {})

    stub = MCPClientStub()
    with pytest.raises(DestructiveToolError):
        stub.call_tool("delete_squad_messages", {})
