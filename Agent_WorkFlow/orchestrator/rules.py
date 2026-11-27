"""Deterministic, zero-model rules layer for SquadChat turn-taking orchestration.

All functions in this module are pure and stateless so they execute in sub-millisecond
CPU time before embedding or LLM stages.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from orchestrator.config import get_thresholds

# Hinglish and English laughter / joke tokens (word-boundary matched)
_LAUGHTER_WORD_RE = re.compile(
    r"\b(?:lol+|lmao+|rofl+|jk|haha+(?:ha)*|hehe+(?:he)*|hihi+|maza+k|just\s+kidding|kidding|joking)\b",
    re.IGNORECASE,
)
_LAUGHTER_NEGATION_RE = re.compile(
    r"\b(?:maza+k\s+(?:nahi|nhi|na|mat)|not\s+(?:a\s+)?joking|not\s+kidding|no\s+joke|serious(?:ly)?)\b",
    re.IGNORECASE,
)
_LAUGHTER_EMOJIS = frozenset({"😂", "🤣", "😆", "😹", "😜", "😝", "😛"})

# Mention pattern avoiding emails like user@example.com
_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_.])@([A-Za-z0-9_-]+)")

# Unambiguous production/staging outage markers (fire even in questions)
_BLOCKER_UNAMBIGUOUS_RE = re.compile(
    r"(?:"
    r"\b(?:502|500|503|504|bad\s+gateway|oomkilled|deadlock|outage)\b"
    r"|\b(?:nahi\s+chal\s+raha|ruk\s+gaya|ruka\s+hua|baith\s+gaya|baith\s+gayi)\b"
    r"|\b(?:crash(?:es|ed|ing)?|blocker)\b"
    r"|\b(?:500|502|503|401|403)\s+(?:de\s+raha|aa\s+raha|error|throw)\b"
    r")",
    re.IGNORECASE,
)

# Contextual failure words (timeout, timed out, timing out, stuck, fail, error, down, regression)
# Require prod/service/error context and are suppressed on ticket/followup questions.
_BLOCKER_CONTEXTUAL_RE = re.compile(
    r"(?:"
    r"\b(?:server|prod(?:uction)?|staging|db|database|redis|api|service|pod|pipeline|build|ci|deploy(?:ment)?|cluster|worker|orders|queries|sync)\b[^.!?\n]{0,45}\b(?:down|fail(?:s|ed|ing)?|broken|error|errors|reject(?:ing)?|exhaust(?:ed)?|stuck|timed?\s*out|timing\s+out|timeout|went\s+red)\b"
    r"|\b(?:critical|severe)\s+regression\b"
    r"|\b(?:fail(?:s|ed|ing)?|error|errors|down)\b[^.!?\n]{0,30}\b(?:prod(?:uction)?|staging|deploy(?:ment)?|build|ci|main|login|signup|checkout|webhook|auth|db|database)\b"
    r")",
    re.IGNORECASE,
)
_FOLLOWUP_QUESTION_CONTEXT_RE = re.compile(
    r"\b(?:wale\s+ticket|ticket\s+pe|vendor\s+ka\s+reply|reply\s+aaya|kya\s+update|pe\s+baat\s+hui)\b",
    re.IGNORECASE,
)
_BLOCKER_NEGATION_RE = re.compile(
    r"\b(?:all\s+(?:tests?\s+)?pass(?:ed)?|sab\s+pass|resolved|fixed|green\s+hai|no\s+errors?|zero\s+errors?|completed\s+successfully)\b",
    re.IGNORECASE,
)

# Open-question patterns: requires '?' AND explicit technical/decision framing
_OPEN_QUESTION_PHRASES_RE = re.compile(
    r"(?:"
    r"\bkisi\s+ko\s+pata\b"
    r"|\bkya\s+(?:hum|hume|humko|ye|yeh)\b[^?\n]{1,65}\bya\b"
    r"|\b(?:rakhein|karein|chahiye|banayein|use\s+karein)\s+ya\b"
    r"|\bhow\s+(?:do\s+we|should\s+we|can\s+we)\b"
    r"|\b(?:should\s+we|do\s+we\s+need|who\s+owns|which\s+\w+\s+handles|what\s+threshold|does\s+anyone\s+know|can\s+someone\s+confirm|are\s+we\s+supporting)\b"
    r")",
    re.IGNORECASE,
)

# Hinglish 2nd-person pronouns / addressing markers
_H2H_PRONOUN_WORDS = (
    "tu",
    "tum",
    "tumne",
    "tumhe",
    "tumhein",
    "tumko",
    "tumhara",
    "tumhari",
    "tera",
    "teri",
    "tere",
    "tujhe",
    "aap",
    "aapne",
    "aapko",
    "aapka",
    "aapki",
)
_H2H_PRONOUN_RE = re.compile(
    r"\b(?:" + "|".join(_H2H_PRONOUN_WORDS) + r")\b",
    re.IGNORECASE,
)

# Very short acknowledgement / filler phrases (Hinglish + English)
_SHORT_ACK_TOKENS = frozenset(
    {
        "ok",
        "okay",
        "k",
        "kk",
        "haan",
        "han",
        "ha",
        "hmm",
        "hm",
        "hmmm",
        "accha",
        "achha",
        "acha",
        "theek",
        "thik",
        "theek hai",
        "thik hai",
        "done",
        "cool",
        "nice",
        "great",
        "sahi",
        "sahi hai",
        "yes",
        "no",
        "nahi",
        "nhi",
        "nope",
        "yep",
        "yup",
        "ty",
        "thanks",
        "thx",
        "shukriya",
        "ji",
    }
)

# Common English/Hinglish pronouns & filler words that must NOT be mistaken for a human name
_NON_NAME_WORDS = frozenset(
    {
        "hi",
        "hey",
        "hello",
        "bhai",
        "yaar",
        "bro",
        "dude",
        "sir",
        "team",
        "guys",
        "all",
        "everyone",
        "koi",
        "kya",
        "kab",
        "kaise",
        "kyu",
        "kyon",
        "yahan",
        "wahan",
        "please",
        "plz",
        "pls",
        "are",
        "is",
        "was",
        "the",
        "a",
        "an",
        "and",
        "or",
        "but",
        "so",
        "if",
        "to",
        "for",
        "in",
        "on",
        "ye",
        "yeh",
        "woh",
        "wo",
        "ab",
        "abhi",
        "kal",
        "aaj",
        "baad",
        "mein",
        "me",
        "ko",
        "ka",
        "ki",
        "ke",
        "se",
        "ne",
        "hai",
        "tha",
        "thi",
        "ho",
        "hoga",
        "kar",
        "karo",
        "kiya",
        "dekh",
        "dekho",
        "bata",
        "batao",
    }
    | set(_H2H_PRONOUN_WORDS)
)

# Default aliases matching SquadChat frontend agentRegistry.js IDs
# Note: 'ai' and 'synapse' route to 'tech-lead' as the canonical general AI entry point.
_DEFAULT_AGENT_ALIASES: dict[str, tuple[str, ...]] = {
    "tech-lead": ("tech-lead", "techlead", "tech_lead", "tech lead", "tl", "ai", "synapse"),
    "qa-agent": ("qa-agent", "qaagent", "qa_agent", "qa", "qa agent"),
    "product-mgr": ("product-mgr", "productmgr", "product_mgr", "product", "pm", "product manager"),
}

# Complete catalog of display template agent IDs from agentRegistry.js.
# Only tech-lead, qa-agent, and product-mgr have backend executable runners.
# The remaining 17 agents are display templates; mentions of them are recognized as agent mentions
# and must never be misclassified as human-to-human.
_KNOWN_TEMPLATE_AGENT_IDS: frozenset[str] = frozenset({
    "workspace-router",
    "backend-eng",
    "tech-lead",
    "qa-agent",
    "product-mgr",
    "security-agent",
    "database-arch",
    "performance-analyst",
    "research-agent",
    "content-strat",
    "market-analyst",
    "frontend-eng",
    "ux-designer",
    "design-systems",
    "a11y-spec",
    "compliance-agent",
    "vuln-researcher",
    "data-analyst",
    "devops-agent",
    "ux-researcher",
    "ai",
    "synapse",
})


@dataclass(frozen=True)
class RuleEvaluation:
    """Pure output of the deterministic rules cascade."""

    mentioned_agents: tuple[str, ...] = ()
    unsupported_mentions: tuple[str, ...] = ()
    replied_to_agent: str | None = None
    is_reply_to_human: bool = False
    is_empty: bool = False
    is_emoji_only: bool = False
    is_laughter_or_joke: bool = False
    is_very_short: bool = False
    is_human_to_human: bool = False
    addressed_human: str | None = None
    is_agent_sender: bool = False
    agent_depth: int = 0
    is_blocker_rule: bool = False
    is_open_question_rule: bool = False
    followup_target_agent: str | None = None
    rule_intent: str | None = None
    matched_rules: tuple[str, ...] = field(default_factory=tuple)
    recommended_action: str = "pass_to_embeddings"  # "speak" | "silence" | "pass_to_embeddings"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _normalize_token(value: str) -> str:
    return re.sub(r"[\s_-]+", "", value.strip().lower())


_KNOWN_TEMPLATE_AGENT_TOKENS: frozenset[str] = frozenset(
    _normalize_token(aid) for aid in _KNOWN_TEMPLATE_AGENT_IDS
)


def build_agent_alias_map(agents: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Build a normalized alias -> canonical agent_id lookup map from agent configs."""
    alias_map: dict[str, str] = {}
    for agent in agents:
        if not agent.get("enabled", True):
            continue
        agent_id = str(agent.get("id", "")).strip()
        if not agent_id:
            continue
        alias_map[_normalize_token(agent_id)] = agent_id
        name = str(agent.get("name", "")).strip()
        if name:
            alias_map[_normalize_token(name)] = agent_id
        for extra in _DEFAULT_AGENT_ALIASES.get(agent_id, ()):
            alias_map[_normalize_token(extra)] = agent_id
    return alias_map


def detect_agent_mentions(
    message: Mapping[str, Any],
    agents: Sequence[Mapping[str, Any]],
) -> tuple[str, ...]:
    """Detect explicit @mentions or structured mentions targeting enabled agents."""
    alias_map = build_agent_alias_map(agents)
    if not alias_map:
        return ()

    found: list[str] = []
    seen: set[str] = set()

    for m in message.get("mentions") or ():
        key = _normalize_token(str(m))
        canonical = alias_map.get(key)
        if canonical and canonical not in seen:
            seen.add(canonical)
            found.append(canonical)

    text = message.get("text") or ""
    for match in _MENTION_RE.finditer(text):
        token = _normalize_token(match.group(1))
        canonical = alias_map.get(token)
        if canonical and canonical not in seen:
            seen.add(canonical)
            found.append(canonical)

    lowered = text.lower()
    for agent in agents:
        if not agent.get("enabled", True):
            continue
        agent_id = str(agent.get("id", "")).strip()
        name = str(agent.get("name", "")).strip()
        if agent_id and name and f"@{name.lower()}" in lowered and agent_id not in seen:
            seen.add(agent_id)
            found.append(agent_id)

    return tuple(found)


def detect_unsupported_agent_mentions(
    message: Mapping[str, Any],
    agents: Sequence[Mapping[str, Any]],
) -> tuple[str, ...]:
    """Detect @mentions of known agent IDs that are not enabled or executable in this squad."""
    alias_map = build_agent_alias_map(agents)
    unsupported: list[str] = []
    seen: set[str] = set()

    def _check(handle: str) -> None:
        token = _normalize_token(handle)
        if token in _KNOWN_TEMPLATE_AGENT_TOKENS and token not in alias_map:
            if handle not in seen:
                seen.add(handle)
                unsupported.append(handle)

    for m in message.get("mentions") or ():
        _check(str(m))

    text = message.get("text") or ""
    for match in _MENTION_RE.finditer(text):
        _check(match.group(1))

    return tuple(unsupported)


def detect_reply_to_agent(
    message: Mapping[str, Any],
    recent: Sequence[Mapping[str, Any]],
    agents: Sequence[Mapping[str, Any]],
) -> str | None:
    """Detect if the message directly replies to a prior agent message."""
    reply_to = message.get("reply_to")
    if not isinstance(reply_to, Mapping):
        return None

    alias_map = build_agent_alias_map(agents)
    enabled_ids = {str(a.get("id")) for a in agents if a.get("enabled", True)}

    if reply_to.get("is_agent") is True:
        cand = str(reply_to.get("agent_id") or reply_to.get("sender_id") or "")
        if cand in enabled_ids:
            return cand
        mapped = alias_map.get(_normalize_token(cand))
        if mapped:
            return mapped

    ref_id = reply_to.get("id")
    if ref_id:
        for prior in recent:
            if prior.get("id") == ref_id and prior.get("is_agent") is True:
                cand = str(prior.get("agent_id") or prior.get("sender_id") or "")
                if cand in enabled_ids:
                    return cand
                mapped = alias_map.get(_normalize_token(cand))
                if mapped:
                    return mapped
    return None


def detect_reply_to_human(
    message: Mapping[str, Any],
    recent: Sequence[Mapping[str, Any]],
) -> bool:
    """Detect if the message explicitly replies via reply_to to a human message."""
    reply_to = message.get("reply_to")
    if not isinstance(reply_to, Mapping):
        return False
    if reply_to.get("is_agent") is False:
        return True
    ref_id = reply_to.get("id")
    if ref_id:
        for prior in recent:
            if prior.get("id") == ref_id and prior.get("is_agent") is False:
                return True
    return False


def _is_emoji_char(ch: str) -> bool:
    code = ord(ch)
    if ch in {"\u200d", "\ufe0f", "\ufe0e"}:
        return True
    if 0x1F3FB <= code <= 0x1F3FF:
        return True
    if (
        0x1F300 <= code <= 0x1FAFF
        or 0x2600 <= code <= 0x27BF
        or 0x2300 <= code <= 0x23FF
    ):
        return True
    return unicodedata.category(ch) == "So"


def is_emoji_only(text: str | None) -> bool:
    """Return True if non-empty text consists solely of emojis and whitespace."""
    if not text:
        return False
    stripped = "".join(ch for ch in text if not ch.isspace())
    if not stripped:
        return False
    has_symbol = any(
        unicodedata.category(ch) == "So" or ord(ch) >= 0x2300
        for ch in stripped
    )
    if not has_symbol:
        return False
    return all(_is_emoji_char(ch) for ch in stripped)


def is_laughter_or_joke(text: str | None) -> bool:
    """Detect laughter markers (lol, haha, emojis) or explicit joke indicators like 'mazak'."""
    if not text:
        return False
    if _LAUGHTER_NEGATION_RE.search(text):
        return False
    if any(ch in _LAUGHTER_EMOJIS for ch in text):
        return True
    return bool(_LAUGHTER_WORD_RE.search(text))


def is_very_short(text: str | None) -> bool:
    """Detect ultra-short acknowledgements or fragments too brief to warrant an agent reply."""
    if not text:
        return True
    cleaned = re.sub(r"[^\w\s?]", "", text, flags=re.UNICODE).strip().lower()
    if not cleaned:
        return True
    if cleaned in _SHORT_ACK_TOKENS:
        return True
    words = cleaned.split()
    return len(words) <= 2 and len(cleaned) <= 8 and "?" not in text


def detect_blocker_rule(text: str | None) -> bool:
    """Detect blocker/outage signals while requiring error/prod context for words like 'timeout'."""
    if not text:
        return False
    if _BLOCKER_NEGATION_RE.search(text):
        return False
    if _BLOCKER_UNAMBIGUOUS_RE.search(text):
        return True
    if _FOLLOWUP_QUESTION_CONTEXT_RE.search(text):
        return False
    # Contextual failure words like timeout/fail/error/stuck do not fire on bare questions
    if "?" in text:
        return False
    return bool(_BLOCKER_CONTEXTUAL_RE.search(text))


def detect_open_question_rule(text: str | None) -> bool:
    """Detect structured open technical/product questions containing '?' plus Hinglish/English framing."""
    if not text or "?" not in text:
        return False
    return bool(_OPEN_QUESTION_PHRASES_RE.search(text))


def extract_human_names(
    recent: Sequence[Mapping[str, Any]],
    extra_human_names: Iterable[str] = (),
) -> tuple[str, ...]:
    """Collect known human participant first/full names from recent messages."""
    names: list[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        cleaned = raw.strip()
        if not cleaned:
            return
        low = cleaned.lower()
        if low not in _NON_NAME_WORDS and low not in seen:
            seen.add(low)
            names.append(cleaned)
        first = cleaned.split()[0]
        first_low = first.lower()
        if len(first_low) >= 2 and first_low not in _NON_NAME_WORDS and first_low not in seen:
            seen.add(first_low)
            names.append(first)

    for msg in recent:
        if msg.get("is_agent") is False:
            _add(str(msg.get("sender_name") or ""))
    for extra in extra_human_names:
        _add(extra)
    return tuple(names)


def detect_human_to_human(
    text: str | None,
    recent: Sequence[Mapping[str, Any]],
    agents: Sequence[Mapping[str, Any]],
    extra_human_names: Iterable[str] = (),
) -> tuple[bool, str | None]:
    """Detect messages addressing another human (e.g. 'Rohan tumne ...' or '@rohan tu ...')."""
    if not text:
        return False, None

    alias_map = build_agent_alias_map(agents)
    known_names = extract_human_names(recent, extra_human_names=extra_human_names)
    known_name_tokens = {_normalize_token(n) for n in known_names}

    for match in _MENTION_RE.finditer(text):
        handle = match.group(1)
        token = _normalize_token(handle)
        # 1. Recognized agents (configured or template) are NEVER human-to-human
        if token in alias_map or token in _KNOWN_TEMPLATE_AGENT_TOKENS:
            continue
        # 2. Handle matches a known human participant in recent squad history
        if token in known_name_tokens:
            return True, handle
        # 3. Explicit vocative pronoun following the mention (e.g. '@rohan tu/tumne...')
        following_text = text[match.end():]
        if re.match(r"\s*,?\s+(?:" + "|".join(_H2H_PRONOUN_WORDS) + r")\b", following_text, re.IGNORECASE):
            return True, handle
        # Unknown handles like @team, @channel, @all without vocative evidence do NOT trigger H2H

    has_pronoun = bool(_H2H_PRONOUN_RE.search(text))
    if has_pronoun:
        for name in known_names:
            pattern = re.compile(rf"\b{re.escape(name)}\b", re.IGNORECASE)
            if pattern.search(text):
                return True, name

    vocative_before = re.search(
        r"(?<![A-Za-z0-9_-])@?([A-Za-z][A-Za-z0-9_-]{1,30})\s*,?\s+(?:"
        + "|".join(_H2H_PRONOUN_WORDS)
        + r")\b",
        text,
        re.IGNORECASE,
    )
    if vocative_before:
        candidate = vocative_before.group(1)
        token = _normalize_token(candidate)
        if (
            candidate.lower() not in _NON_NAME_WORDS
            and token not in alias_map
            and token not in _KNOWN_TEMPLATE_AGENT_TOKENS
        ):
            return True, candidate

    vocative_after = re.search(
        r"\b(?:"
        + "|".join(_H2H_PRONOUN_WORDS)
        + r")\b[^?!.\n]{0,35}(?<![A-Za-z0-9_-])([A-Z][A-Za-z0-9_-]{1,30})(?![A-Za-z0-9_-])",
        text,
    )
    if vocative_after:
        candidate = vocative_after.group(1)
        token = _normalize_token(candidate)
        if (
            candidate.lower() not in _NON_NAME_WORDS
            and token not in alias_map
            and token not in _KNOWN_TEMPLATE_AGENT_TOKENS
        ):
            return True, candidate

    return False, None


def detect_recent_agent_followup(
    message: Mapping[str, Any],
    recent: Sequence[Mapping[str, Any]],
    agents: Sequence[Mapping[str, Any]],
    *,
    recent_window: int | None = None,
    max_words: int | None = None,
) -> str | None:
    """Treat a short human message right after an agent turn as a conversational followup.

    Returns the target agent_id if an enabled agent spoke within the last N messages,
    the new message is from a human, is short (<= max_words, not pure ack/emoji/laughter),
    and does NOT reply to or address another human.
    """
    if message.get("is_agent") is True:
        return None
    text = (message.get("text") or "").strip()
    if not text or is_emoji_only(text) or is_laughter_or_joke(text):
        return None
    if detect_reply_to_human(message, recent):
        return None

    cfg = get_thresholds()
    n_window = cfg.followup_recent_window if recent_window is None else recent_window
    word_limit = cfg.followup_max_words if max_words is None else max_words
    if n_window <= 0 or not recent:
        return None

    words = text.split()
    if len(words) > word_limit:
        return None

    # Bare 1-2 word acknowledgements ('ok', 'thanks', 'theek hai') remain silent
    cleaned = re.sub(r"[^\w\s?]", "", text, flags=re.UNICODE).strip().lower()
    if cleaned in _SHORT_ACK_TOKENS and "?" not in text:
        return None

    h2h, _ = detect_human_to_human(text, recent, agents)
    if h2h:
        return None

    alias_map = build_agent_alias_map(agents)
    enabled_ids = {str(a.get("id")) for a in agents if a.get("enabled", True)}

    for prior in reversed(recent[-n_window:]):
        if prior.get("is_agent") is True:
            cand = str(prior.get("agent_id") or prior.get("sender_id") or "")
            if cand in enabled_ids:
                return cand
            mapped = alias_map.get(_normalize_token(cand))
            if mapped:
                return mapped
    return None


def evaluate_rules(
    message: Mapping[str, Any],
    recent: Sequence[Mapping[str, Any]] = (),
    agents: Sequence[Mapping[str, Any]] = (),
    extra_human_names: Iterable[str] = (),
    *,
    recent_window: int | None = None,
    followup_max_words: int | None = None,
) -> RuleEvaluation:
    """Run all deterministic rules and return a structured RuleEvaluation."""
    text = message.get("text")
    is_agent_sender = bool(message.get("is_agent", False))
    agent_depth = int(message.get("depth") or (1 if is_agent_sender else 0))

    mentioned = detect_agent_mentions(message, agents)
    unsupported = detect_unsupported_agent_mentions(message, agents)
    replied_agent = detect_reply_to_agent(message, recent, agents)
    reply_human = detect_reply_to_human(message, recent)
    empty = not (text and text.strip())
    emoji_only = is_emoji_only(text)
    laughter = is_laughter_or_joke(text)
    short = is_very_short(text) if not empty else True
    h2h, addressed_human = detect_human_to_human(
        text,
        recent,
        agents,
        extra_human_names=extra_human_names,
    )
    blocker_hit = detect_blocker_rule(text)
    oq_hit = detect_open_question_rule(text)
    followup_agent = detect_recent_agent_followup(
        message,
        recent,
        agents,
        recent_window=recent_window,
        max_words=followup_max_words,
    )

    matched: list[str] = []
    if is_agent_sender:
        matched.append("agent_sender")
    if empty:
        matched.append("empty_or_whitespace")
    if mentioned:
        matched.append("agent_mention")
    if unsupported:
        matched.append("unsupported_agent_mention")
    if replied_agent:
        matched.append("reply_to_agent")
    if reply_human:
        matched.append("reply_to_human")
    if emoji_only:
        matched.append("emoji_only")
    if laughter:
        matched.append("laughter_or_joke")
    if short and not empty:
        matched.append("very_short")
    if h2h:
        matched.append("human_to_human")
    if blocker_hit:
        matched.append("blocker_pattern")
    if oq_hit:
        matched.append("open_question_pattern")
    if followup_agent and not mentioned and not replied_agent:
        matched.append("recent_agent_followup")

    rule_intent: str | None = None
    if empty or is_agent_sender:
        action = "silence"
    elif mentioned or replied_agent:
        action = "speak"
        if blocker_hit:
            rule_intent = "blocker"
        elif oq_hit:
            rule_intent = "open_question"
        elif replied_agent:
            rule_intent = "followup"
    elif unsupported:
        action = "silence"
        rule_intent = "unsupported_agent"
    elif emoji_only or laughter or reply_human or h2h or short:
        action = "silence"
        if h2h:
            rule_intent = "human_to_human"
        elif reply_human:
            rule_intent = "reply_to_human"
        elif emoji_only:
            rule_intent = "emoji_only"
        elif laughter:
            rule_intent = "laughter_or_joke"
        elif short:
            rule_intent = "very_short"
    elif blocker_hit:
        action = "speak"
        rule_intent = "blocker"
    elif oq_hit:
        action = "speak"
        rule_intent = "open_question"
    elif followup_agent:
        action = "speak"
        rule_intent = "followup"
    else:
        action = "pass_to_embeddings"

    return RuleEvaluation(
        mentioned_agents=mentioned,
        unsupported_mentions=unsupported,
        replied_to_agent=replied_agent,
        is_reply_to_human=reply_human,
        is_empty=empty,
        is_emoji_only=emoji_only,
        is_laughter_or_joke=laughter,
        is_very_short=short,
        is_human_to_human=h2h,
        addressed_human=addressed_human,
        is_agent_sender=is_agent_sender,
        agent_depth=agent_depth,
        is_blocker_rule=blocker_hit,
        is_open_question_rule=oq_hit,
        followup_target_agent=followup_agent,
        rule_intent=rule_intent,
        matched_rules=tuple(matched),
        recommended_action=action,
    )
