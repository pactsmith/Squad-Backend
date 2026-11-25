"""Unit tests for deterministic rules layer (orchestrator/rules.py), including Hinglish cases."""

from __future__ import annotations

from orchestrator.rules import (
    detect_agent_mentions,
    detect_human_to_human,
    detect_reply_to_agent,
    evaluate_rules,
    is_emoji_only,
    is_laughter_or_joke,
    is_very_short,
)

SAMPLE_AGENTS = [
    {"id": "tech-lead", "name": "Tech Lead", "enabled": True},
    {"id": "qa-agent", "name": "QA Agent", "enabled": True},
    {"id": "product-mgr", "name": "Product Manager", "enabled": True},
]


def _msg(
    text: str | None,
    *,
    msg_id: str = "m1",
    sender_id: str = "u1",
    sender_name: str = "Aarav",
    is_agent: bool = False,
    reply_to: dict | None = None,
    mentions: list[str] | None = None,
    depth: int = 0,
) -> dict:
    return {
        "id": msg_id,
        "sender_id": sender_id,
        "sender_name": sender_name,
        "text": text,
        "is_agent": is_agent,
        "reply_to": reply_to,
        "mentions": mentions or [],
        "depth": depth,
        "created_at": "2026-11-26T00:00:00Z",
    }


def test_agent_mentions_and_email_non_false_positive() -> None:
    assert detect_agent_mentions(_msg("@tech-lead please PR dekh lo"), SAMPLE_AGENTS) == ("tech-lead",)
    assert detect_agent_mentions(_msg("@qa staging check karo"), SAMPLE_AGENTS) == ("qa-agent",)
    assert detect_agent_mentions(_msg("@Product Manager scope clear karo"), SAMPLE_AGENTS) == ("product-mgr",)
    # Email address must NOT trigger @mention
    assert detect_agent_mentions(_msg("mail me at qa@company.com"), SAMPLE_AGENTS) == ()


def test_reply_to_agent_from_inline_flag_and_recent_history() -> None:
    inline = _msg(
        "haan ye wala fix try karte hain",
        reply_to={"id": "m0", "is_agent": True, "agent_id": "tech-lead"},
    )
    assert detect_reply_to_agent(inline, [], SAMPLE_AGENTS) == "tech-lead"

    recent = [_msg("Check auth middleware", msg_id="m-agent-1", sender_id="qa-agent", is_agent=True)]
    via_recent = _msg("haan kar liya", reply_to={"id": "m-agent-1"})
    assert detect_reply_to_agent(via_recent, recent, SAMPLE_AGENTS) == "qa-agent"

    to_human = _msg("sahi bol rahe ho", reply_to={"id": "m-h1", "is_agent": False, "sender_id": "u2"})
    assert detect_reply_to_agent(to_human, [], SAMPLE_AGENTS) is None


def test_emoji_only_detection() -> None:
    assert is_emoji_only("😂") is True
    assert is_emoji_only("👍👍🔥") is True
    assert is_emoji_only("  😂  ") is True
    assert is_emoji_only("ok 👍") is False
    assert is_emoji_only("   ") is False
    assert is_emoji_only(None) is False


def test_laughter_and_joke_markers_hinglish_and_negation() -> None:
    assert is_laughter_or_joke("lol ye kya code hai") is True
    assert is_laughter_or_joke("hahaha mast joke tha") is True
    assert is_laughter_or_joke("arey mazak kar raha hu bhai 😂") is True
    assert is_laughter_or_joke("mazaak tha yaar jk") is True
    # Negation should NOT suppress serious blocker messages
    assert is_laughter_or_joke("mazak nahi prod db down hai") is False
    assert is_laughter_or_joke("not joking, API returning 500") is False


def test_very_short_messages() -> None:
    assert is_very_short("ok") is True
    assert is_very_short("haan") is True
    assert is_very_short("theek hai") is True
    assert is_very_short("hmm") is True
    assert is_very_short("accha") is True
    assert is_very_short("prod 502 de raha?") is False
    assert is_very_short("login flow fail ho raha hai staging pe") is False


def test_human_to_human_addressing_hinglish() -> None:
    recent = [
        _msg("Deployment start kiya", msg_id="m0", sender_id="u2", sender_name="Rohan Verma", is_agent=False),
        _msg("Tests chal rahe hain", msg_id="m1", sender_id="u3", sender_name="Priya Sharma", is_agent=False),
    ]
    h2h, target = detect_human_to_human("Rohan tumne PR merge kiya kya?", recent, SAMPLE_AGENTS)
    assert h2h is True and target == "Rohan"

    h2h2, target2 = detect_human_to_human("Priya aap staging check kar lena", recent, SAMPLE_AGENTS)
    assert h2h2 is True and target2 == "Priya"

    h2h3, target3 = detect_human_to_human("Vikram tu deploy mat karna abhi", [], SAMPLE_AGENTS)
    assert h2h3 is True and target3 == "Vikram"

    h2h4, target4 = detect_human_to_human("@rohan dekho zara", recent, SAMPLE_AGENTS)
    assert h2h4 is True and target4 == "rohan"

    # Addressing an agent must NOT be misclassified as human-to-human
    h2h_agent, _ = detect_human_to_human("@tech-lead aap batao", recent, SAMPLE_AGENTS)
    assert h2h_agent is False


def test_evaluate_rules_cascade_precedence() -> None:
    # 1. Agent sender silenced (loop safety)
    r_agent = evaluate_rules(_msg("I checked the logs", is_agent=True, depth=1), [], SAMPLE_AGENTS)
    assert r_agent.recommended_action == "silence"
    assert "agent_sender" in r_agent.matched_rules

    # 2. Explicit mention wins even on short message
    r_mention = evaluate_rules(_msg("@tech-lead?"), [], SAMPLE_AGENTS)
    assert r_mention.recommended_action == "speak"
    assert r_mention.mentioned_agents == ("tech-lead",)

    # 3. Joke / emoji / short filler -> silence
    assert evaluate_rules(_msg("😂😂"), [], SAMPLE_AGENTS).recommended_action == "silence"
    assert evaluate_rules(_msg("haha mast mazak tha"), [], SAMPLE_AGENTS).recommended_action == "silence"
    assert evaluate_rules(_msg("theek hai"), [], SAMPLE_AGENTS).recommended_action == "silence"

    # 4. Blocker and open_question rule hits (without laughter/h2h) -> speak directly
    r_blk = evaluate_rules(_msg("Staging pe auth token refresh 502 error de raha hai"), [], SAMPLE_AGENTS)
    assert r_blk.recommended_action == "speak"
    assert r_blk.rule_intent == "blocker"

    r_oq = evaluate_rules(_msg("Kya hum retry limit 3 rakhein ya 5 rakhein?"), [], SAMPLE_AGENTS)
    assert r_oq.recommended_action == "speak"
    assert r_oq.rule_intent == "open_question"

    # 5. Hinglish negative: joke mentioning "fail" must still silence via laughter guard
    r_joke_fail = evaluate_rules(_msg("haha mera code fail ho gaya aaj toh party hogi lol"), [], SAMPLE_AGENTS)
    assert r_joke_fail.recommended_action == "silence"
    assert "laughter_or_joke" in r_joke_fail.matched_rules

    # 6. Human-to-human question mentioning '?' stays silent
    r_h2h_q = evaluate_rules(_msg("Rohan tumne build fail dekha kya?"), [], SAMPLE_AGENTS)
    assert r_h2h_q.recommended_action == "silence"
    assert "human_to_human" in r_h2h_q.matched_rules

    # 7. Regression: cal-fu-03 ticket timeout question must NOT fire blocker_pattern
    r_fu_timeout = evaluate_rules(
        _msg("us billing webhook timeout wale ticket pe vendor ka reply aaya abhi?"),
        [],
        SAMPLE_AGENTS,
    )
    assert r_fu_timeout.is_blocker_rule is False
    assert r_fu_timeout.recommended_action == "pass_to_embeddings"

    # 8. Active timeout with prod/service error context (non-question) fires blocker_pattern
    r_prod_timeout = evaluate_rules(
        _msg("prod API gateway timeout aa raha hai orders stuck hain"),
        [],
        SAMPLE_AGENTS,
    )
    assert r_prod_timeout.is_blocker_rule is True
    assert r_prod_timeout.recommended_action == "speak"

    # 9. Substantive status/followup message without blocker/oq triggers -> pass_to_embeddings
    r_real = evaluate_rules(_msg("Kal jo schema changes review ke liye bheje the unpar update chahiye"), [], SAMPLE_AGENTS)
    assert r_real.recommended_action == "pass_to_embeddings"


def test_recent_agent_followup_state_rule_and_human_reply_override() -> None:
    recent_with_agent = [
        _msg("Auth middleware ke error logs check kar lo", msg_id="m0", sender_id="tech-lead", sender_name="Tech Lead", is_agent=True),
        _msg("check kar raha hu", msg_id="m1", sender_id="u2", sender_name="Priya", is_agent=False),
    ]
    # Short human message right after agent within window -> treated as followup to tech-lead
    r_fu = evaluate_rules(_msg("aur Redis timeout bhi check karein?"), recent_with_agent, SAMPLE_AGENTS)
    assert r_fu.followup_target_agent == "tech-lead"
    assert r_fu.rule_intent == "followup"
    assert r_fu.recommended_action == "speak"

    # Human replying directly to another human via reply_to right after an agent message -> SILENCE
    r_human_reply = evaluate_rules(
        _msg("haan tumne sahi kaha", reply_to={"id": "m1"}),
        recent_with_agent,
        SAMPLE_AGENTS,
    )
    assert r_human_reply.is_reply_to_human is True
    assert r_human_reply.followup_target_agent is None
    assert r_human_reply.recommended_action == "silence"

    # Human addressing another human by name right after an agent message -> SILENCE
    r_human_named = evaluate_rules(
        _msg("Priya tumne merge kar diya?"),
        recent_with_agent,
        SAMPLE_AGENTS,
    )
    assert r_human_named.is_human_to_human is True
    assert r_human_named.recommended_action == "silence"
