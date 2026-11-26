"""Centralized orchestrator configuration and thresholds.

WARNING: Every numeric threshold below is an initial GUESS for prototype/demo tuning.
Calibrate all values against shadow logs (logging/shadow_log.py) and real SquadChat traffic.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class OrchestratorThresholds:
    """All tunable rules, embedding, and policy thresholds in one place.

    NOTE: Numeric thresholds are starter GUESSES and must be tuned using real shadow logs.
    """

    # Embedding preprocessing & inference settings
    max_length: int = 64
    query_prefix: str = "query: "

    # Intent matching thresholds (GUESS — calibrated conservatively toward silence)
    # Cosine similarity with L2-normalized E5 embeddings (higher = closer)
    intent_min_score: float = 0.87  # GUESS: E5-small gibberish sits ~0.84-0.85; real matches ~0.89-0.95
    intent_min_gap: float = 0.015   # GUESS: minimum margin between top-1 and top-2 intent examples

    # FakeEmbedder thresholds (used ONLY when ONNX model is unavailable / EMBEDDER_BACKEND=fake)
    fake_intent_min_score: float = 0.25  # GUESS: n-gram cosine threshold for deterministic FakeEmbedder
    fake_intent_min_gap: float = 0.03    # GUESS: n-gram cosine margin for FakeEmbedder

    # Agent domain matching thresholds (GUESS)
    domain_min_score: float = 0.86       # GUESS: real E5 domain threshold (above ~0.84 gibberish floor)
    fake_domain_min_score: float = 0.22  # GUESS: FakeEmbedder domain threshold

    # Turn-taking / silence policy guesses (used further in Step 4)
    poll_interval_sec: float = 2.0                 # GUESS: Supabase REST polling interval
    recent_history_limit: int = 15                 # GUESS: per-squad recent messages fetched in live mode
    followup_recent_window: int = 3                # GUESS: look back N recent messages for agent continuity
    followup_max_words: int = 12                   # GUESS: max words for a short human followup right after agent
    default_wait_before_speaking_sec: float = 6.0  # GUESS: 5-10s human grace window
    max_agent_depth: int = 1
    default_cooldown_sec: float = 30.0             # GUESS: per-agent cooldown
    default_max_msgs_per_10min: int = 4            # GUESS: per-agent rate cap

    # Intents that warrant agent silence by default (unless explicitly @mentioned)
    silent_intents: tuple[str, ...] = ("no_action", "joke", "sarcasm", "casual", "status_update")
    actionable_intents: tuple[str, ...] = ("blocker", "open_question", "followup")


def get_thresholds() -> OrchestratorThresholds:
    """Load thresholds, allowing explicit env overrides for tuning experiments."""
    return OrchestratorThresholds(
        intent_min_score=float(os.getenv("INTENT_MIN_SCORE", "0.87")),
        intent_min_gap=float(os.getenv("INTENT_MIN_GAP", "0.015")),
        fake_intent_min_score=float(os.getenv("FAKE_INTENT_MIN_SCORE", "0.25")),
        fake_intent_min_gap=float(os.getenv("FAKE_INTENT_MIN_GAP", "0.03")),
        domain_min_score=float(os.getenv("DOMAIN_MIN_SCORE", "0.86")),
        fake_domain_min_score=float(os.getenv("FAKE_DOMAIN_MIN_SCORE", "0.22")),
        poll_interval_sec=float(os.getenv("POLL_INTERVAL_SEC", "2.0")),
        recent_history_limit=max(1, int(os.getenv("RECENT_HISTORY_LIMIT", "15"))),
        followup_recent_window=int(os.getenv("FOLLOWUP_RECENT_WINDOW", "3")),
        followup_max_words=int(os.getenv("FOLLOWUP_MAX_WORDS", "12")),
        default_wait_before_speaking_sec=float(os.getenv("WAIT_BEFORE_SPEAKING_SEC", "6.0")),
        max_agent_depth=min(1, max(0, int(os.getenv("MAX_AGENT_DEPTH", "1")))),
    )


DEFAULT_MODEL_DIR = Path(os.getenv("MODEL_DIR", str(BASE_DIR / "models" / "multilingual-e5-small-int8")))
DEFAULT_INTENT_CACHE_PATH = Path(
    os.getenv("INTENT_EMBEDDINGS_CACHE", str(BASE_DIR / "models" / "intents_cache.npy"))
)
INTENTS_DIR = BASE_DIR / "orchestrator" / "intents"
DOMAINS_DIR = BASE_DIR / "agents" / "domains"
