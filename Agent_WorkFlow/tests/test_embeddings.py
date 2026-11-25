"""Unit and integration tests for Step 3 embedding layer, starter intent/domain datasets, and caching."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import numpy as np
import pytest

from orchestrator.config import DEFAULT_MODEL_DIR, DOMAINS_DIR, INTENTS_DIR, get_thresholds
from orchestrator.embeddings import (
    CachedMatcher,
    FakeEmbedder,
    OnnxEmbedder,
    l2_normalize,
    match_agent_domains,
    match_intent,
    mean_pool,
)


def test_starter_intent_and_domain_files_have_synthetic_flags_and_no_duplicates() -> None:
    expected_intents = {
        "blocker",
        "casual",
        "followup",
        "joke",
        "open_question",
        "sarcasm",
        "status_update",
    }
    intent_files = sorted(INTENTS_DIR.glob("*.json"))
    assert {p.stem for p in intent_files} == expected_intents

    seen_examples: set[str] = set()
    for path in intent_files:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data.get("synthetic") is True, f"{path.name} missing synthetic=true"
        assert "human review" in data.get("review_note", "").lower()
        examples = data.get("examples", [])
        assert 15 <= len(examples) <= 20, f"{path.name} has {len(examples)} examples"
        for ex in examples:
            norm = ex.strip().lower()
            assert norm not in seen_examples, f"Duplicate intent example across files: {ex}"
            seen_examples.add(norm)

    expected_domains = {"product", "qa", "tech_lead"}
    domain_files = sorted(DOMAINS_DIR.glob("*.json"))
    assert {p.stem for p in domain_files} == expected_domains
    for path in domain_files:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data.get("synthetic") is True
        assert "human review" in data.get("review_note", "").lower()
        assert 15 <= len(data.get("examples", [])) <= 20


def test_mean_pool_and_l2_normalize_math() -> None:
    hidden = np.array(
        [[[1.0, 0.0], [3.0, 0.0], [999.0, 999.0]]],
        dtype=np.float32,
    )
    mask = np.array([[1, 1, 0]], dtype=np.int64)
    pooled = mean_pool(hidden, mask)
    assert np.allclose(pooled, [[2.0, 0.0]])
    normed = l2_normalize(pooled)
    assert np.allclose(normed, [[1.0, 0.0]])


def test_fake_embedder_normalization_caching_and_silence_gap(tmp_path: Path) -> None:
    emb = FakeEmbedder(max_length=64, query_prefix="query: ")
    vecs = emb.embed(["staging server 502 error de raha hai", "haha lol mast joke tha"])
    assert vecs.shape == (2, 384)
    assert np.allclose(np.linalg.norm(vecs, axis=1), [1.0, 1.0], atol=1e-5)

    cache_file = tmp_path / "intents_cache.npy"
    matcher_1 = CachedMatcher(
        examples_dir=INTENTS_DIR,
        key_field="intent",
        cache_path=cache_file,
        embedder=emb,
    )
    assert matcher_1.loaded_from_cache is False
    assert cache_file.is_file()

    matcher_2 = CachedMatcher(
        examples_dir=INTENTS_DIR,
        key_field="intent",
        cache_path=cache_file,
        embedder=emb,
    )
    assert matcher_2.loaded_from_cache is True
    assert np.allclose(matcher_1.matrix, matcher_2.matrix)

    # Collapsing joke/sarcasm/casual -> no_action in matcher output
    res_no_action = match_intent(
        "haha bilkul friday ko force push mazak chal raha hai lol",
        embedder=emb,
        cache_path=cache_file,
    )
    assert res_no_action.raw_top_intent == "no_action"
    assert "joke" not in res_no_action.all_scores
    assert "sarcasm" not in res_no_action.all_scores
    assert "casual" not in res_no_action.all_scores

    # Low-score gibberish should default to silence
    res_silent = match_intent(
        "zzzzxqwert plmokn",
        embedder=emb,
        cache_path=cache_file,
    )
    assert res_silent.silenced is True
    assert res_silent.top_intent is None

    # Small gap threshold forces silence even if top score passes min_score
    strict_cfg = get_thresholds()
    strict_cfg = type(strict_cfg)(
        **{
            **strict_cfg.__dict__,
            "fake_intent_min_score": 0.01,
            "fake_intent_min_gap": 0.99,
        }
    )
    res_gap = match_intent(
        "staging pe 502 error aa raha hai",
        embedder=emb,
        thresholds=strict_cfg,
        cache_path=cache_file,
    )
    assert res_gap.silenced is True
    assert res_gap.silence_reason is not None and res_gap.silence_reason.startswith("small_gap")


@pytest.mark.skipif(
    not (DEFAULT_MODEL_DIR.is_dir() and any(DEFAULT_MODEL_DIR.glob("*.onnx"))),
    reason="Exported ONNX model not present in models/ (run scripts/export_models.py)",
)
def test_real_onnx_embedder_inputs_caching_and_latency(tmp_path: Path) -> None:
    emb = OnnxEmbedder(DEFAULT_MODEL_DIR, max_length=64, query_prefix="query: ")
    assert "input_ids" in emb.input_names
    assert "attention_mask" in emb.input_names
    assert emb.is_fake is False

    # Build/load .npy intent cache
    cache_file = tmp_path / "real_intents.npy"
    res_blocker = match_intent(
        "production payment webhook 500 error throw kar raha hai",
        embedder=emb,
        cache_path=cache_file,
    )
    assert res_blocker.raw_top_intent == "blocker"

    # Measure warm single-message embedding + matching latency
    samples = [
        "staging database connection timeout de raha hai",
        "wah bhai bina test kiye push kar diya zabardast",
        "kya hum token expiry 30 min rakh sakte hain?",
        "good morning team chai peene chalein",
    ]
    latencies = []
    for text in samples * 5:
        t0 = time.perf_counter()
        q_vec = emb.embed([text])[0]
        _ = match_intent(text, embedder=emb, cache_path=cache_file, query_vec=q_vec)
        _ = match_agent_domains(text, embedder=emb, cache_path=tmp_path / "real_domains.npy", query_vec=q_vec)
        latencies.append((time.perf_counter() - t0) * 1000.0)
    p50 = sorted(latencies)[len(latencies) // 2]
    assert p50 < 50.0, f"Expected warm p50 < 50ms on CPU, measured {p50:.2f}ms"
