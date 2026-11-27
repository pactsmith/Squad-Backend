"""Local CPU embedding layer and intent/domain similarity matcher for SquadChat.

Supports:
1. Real ONNX Runtime inference for intfloat/multilingual-e5-small (int8 or fp32).
2. Deterministic FakeEmbedder fallback (for offline CI or when models/ is absent).

Features required by spec:
- Model/session loaded once at startup via get_embedder() cache.
- Prepends "query: " prefix before tokenization.
- Truncates/pads to max_length=64.
- Attention-mask-weighted mean pooling + L2 normalization.
- Cosine similarity via dot product on normalized vectors.
- Caches intent & domain embeddings to gitignored .npy files.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence

import numpy as np

from orchestrator.config import (
    DEFAULT_INTENT_CACHE_PATH,
    DEFAULT_MODEL_DIR,
    DOMAINS_DIR,
    INTENTS_DIR,
    OrchestratorThresholds,
    get_thresholds,
)

_TOKEN_RE = re.compile(r"[a-z0-9_]+|[\U0001F300-\U0001FAFF]", re.IGNORECASE)

# Merge joke, sarcasm, and casual into a single non-actionable intent at match time
INTENT_COLLAPSE_MAP: dict[str, str] = {
    "joke": "no_action",
    "sarcasm": "no_action",
    "casual": "no_action",
}


class EmbedderProtocol(Protocol):
    backend_name: str
    is_fake: bool
    input_names: tuple[str, ...]
    output_names: tuple[str, ...]

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        ...


def l2_normalize(vectors: np.ndarray) -> np.ndarray:
    """L2-normalize a 2D array row-wise into unit float32 vectors."""
    arr = np.asarray(vectors, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr[None, :]
    norms = np.linalg.norm(arr, axis=-1, keepdims=True)
    return arr / np.maximum(norms, 1e-12)


def mean_pool(last_hidden_state: np.ndarray, attention_mask: np.ndarray) -> np.ndarray:
    """Compute attention-mask-weighted mean pooling over sequence tokens."""
    mask = np.asarray(attention_mask, dtype=np.float32)[..., None]
    summed = (np.asarray(last_hidden_state, dtype=np.float32) * mask).sum(axis=1)
    counts = np.maximum(mask.sum(axis=1), 1e-9)
    return summed / counts


class OnnxEmbedder:
    """CPU ONNX Runtime embedder for intfloat/multilingual-e5-small."""

    def __init__(
        self,
        model_dir: Path | str,
        *,
        max_length: int = 64,
        query_prefix: str = "query: ",
        onnx_filename: str | None = None,
        intra_op_threads: int | None = None,
    ) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.model_dir = Path(model_dir)
        if not self.model_dir.is_dir():
            raise FileNotFoundError(f"ONNX model directory not found: {self.model_dir}")

        self.onnx_path = self._resolve_onnx_file(self.model_dir, onnx_filename)
        tokenizer_path = self.model_dir / "tokenizer.json"
        if not tokenizer_path.is_file():
            raise FileNotFoundError(f"Tokenizer file not found: {tokenizer_path}")

        self.max_length = max_length
        self.query_prefix = query_prefix
        self.is_fake = False
        self.backend_name = (
            "onnx_int8" if "quant" in self.onnx_path.name.lower() or "int8" in self.model_dir.name.lower() else "onnx_fp32"
        )

        self.tokenizer = Tokenizer.from_file(str(tokenizer_path))
        pad_id = self.tokenizer.token_to_id("<pad>")
        if pad_id is None:
            pad_id = 1
        self.tokenizer.enable_truncation(max_length=self.max_length)
        self.tokenizer.enable_padding(pad_id=pad_id, pad_token="<pad>")

        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        if intra_op_threads is not None and intra_op_threads > 0:
            opts.intra_op_num_threads = intra_op_threads
        else:
            cpu_count = os.cpu_count() or 4
            opts.intra_op_num_threads = min(4, cpu_count)

        self.session = ort.InferenceSession(
            str(self.onnx_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        # Verify real model input/output tensor names dynamically instead of assuming
        self.input_names = tuple(inp.name for inp in self.session.get_inputs())
        self.output_names = tuple(out.name for out in self.session.get_outputs())
        if "input_ids" not in self.input_names or "attention_mask" not in self.input_names:
            raise RuntimeError(
                f"Unexpected ONNX inputs {self.input_names} in {self.onnx_path}"
            )
        self._primary_output_name = (
            "last_hidden_state"
            if "last_hidden_state" in self.output_names
            else self.output_names[0]
        )

    @staticmethod
    def _resolve_onnx_file(model_dir: Path, explicit_name: str | None) -> Path:
        if explicit_name:
            cand = model_dir / explicit_name
            if not cand.is_file():
                raise FileNotFoundError(f"ONNX file not found: {cand}")
            return cand
        for name in ("model_quantized.onnx", "model_int8.onnx", "model.onnx"):
            cand = model_dir / name
            if cand.is_file():
                return cand
        onnx_files = sorted(model_dir.glob("*.onnx"))
        if not onnx_files:
            raise FileNotFoundError(f"No .onnx file found inside {model_dir}")
        return onnx_files[0]

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 384), dtype=np.float32)

        prefixed = [f"{self.query_prefix}{(t or '').strip()}" for t in texts]
        encodings = self.tokenizer.encode_batch(prefixed)

        input_ids = np.array([enc.ids for enc in encodings], dtype=np.int64)
        attention_mask = np.array([enc.attention_mask for enc in encodings], dtype=np.int64)

        feed: dict[str, np.ndarray] = {
            "input_ids": input_ids,
            "attention_mask": attention_mask,
        }
        if "token_type_ids" in self.input_names:
            feed["token_type_ids"] = np.zeros_like(input_ids, dtype=np.int64)

        outputs = self.session.run([self._primary_output_name], feed)
        token_embeddings = outputs[0]
        if token_embeddings.ndim == 2:
            return l2_normalize(token_embeddings)
        pooled = mean_pool(token_embeddings, attention_mask)
        return l2_normalize(pooled)


class FakeEmbedder:
    """Deterministic local fallback embedder using hashed word + character n-grams.

    Marked is_fake=True. Used ONLY when EMBEDDER_BACKEND=fake or no ONNX model is present.
    """

    def __init__(
        self,
        *,
        dim: int = 384,
        max_length: int = 64,
        query_prefix: str = "query: ",
    ) -> None:
        self.dim = dim
        self.max_length = max_length
        self.query_prefix = query_prefix
        self.is_fake = True
        self.backend_name = "fake"
        self.input_names = ("input_ids", "attention_mask")
        self.output_names = ("sentence_embedding",)

    def _encode_single(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dim, dtype=np.float32)
        cleaned = f"{self.query_prefix}{(text or '').strip().lower()}"
        words = _TOKEN_RE.findall(cleaned)[: self.max_length]
        if not words:
            return vec

        features: list[tuple[str, float]] = []
        for w in words:
            features.append((f"w:{w}", 2.0))
            if len(w) >= 3:
                for i in range(len(w) - 2):
                    features.append((f"c3:{w[i : i + 3]}", 1.0))

        for feat, weight in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            raw = int.from_bytes(digest, "little")
            idx = raw % self.dim
            sign = 1.0 if ((raw >> 63) & 1) == 0 else -1.0
            vec[idx] += sign * weight
        return vec

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        mat = np.stack([self._encode_single(t or "") for t in texts], axis=0)
        return l2_normalize(mat)


_EMBEDDER_CACHE: dict[tuple[str, str, int], EmbedderProtocol] = {}


def get_embedder(
    *,
    backend: str | None = None,
    model_dir: Path | str | None = None,
    thresholds: OrchestratorThresholds | None = None,
) -> EmbedderProtocol:
    """Load and cache the configured embedder once at startup."""
    cfg = thresholds or get_thresholds()
    chosen_backend = (backend or os.getenv("EMBEDDER_BACKEND", "auto")).strip().lower()
    resolved_dir = Path(model_dir) if model_dir is not None else DEFAULT_MODEL_DIR
    cache_key = (chosen_backend, str(resolved_dir.resolve()), cfg.max_length)

    if cache_key in _EMBEDDER_CACHE:
        return _EMBEDDER_CACHE[cache_key]

    instance: EmbedderProtocol
    if chosen_backend == "fake":
        instance = FakeEmbedder(max_length=cfg.max_length, query_prefix=cfg.query_prefix)
    elif chosen_backend == "onnx":
        instance = OnnxEmbedder(
            resolved_dir,
            max_length=cfg.max_length,
            query_prefix=cfg.query_prefix,
        )
    else:
        # "auto": prefer real ONNX model when exported locally, fallback cleanly to FakeEmbedder
        if resolved_dir.is_dir() and any(resolved_dir.glob("*.onnx")):
            instance = OnnxEmbedder(
                resolved_dir,
                max_length=cfg.max_length,
                query_prefix=cfg.query_prefix,
            )
        else:
            instance = FakeEmbedder(max_length=cfg.max_length, query_prefix=cfg.query_prefix)

    _EMBEDDER_CACHE[cache_key] = instance
    return instance


@dataclass(frozen=True)
class IntentMatchResult:
    top_intent: str | None
    raw_top_intent: str
    score: float
    second_intent: str | None
    second_score: float
    gap: float
    silenced: bool
    silence_reason: str | None
    all_scores: dict[str, float]
    backend: str
    is_fake: bool


@dataclass(frozen=True)
class DomainMatchResult:
    agent_scores: dict[str, float]
    top_agent: str | None
    top_score: float
    second_agent: str | None
    gap: float
    matched_agents: tuple[str, ...]
    backend: str


def _load_example_files(
    directory: Path,
    key_field: str,
) -> tuple[list[tuple[str, str]], str]:
    """Load sorted (label, text) pairs and compute a deterministic SHA256 fingerprint."""
    pairs: list[tuple[str, str]] = []
    hasher = hashlib.sha256()
    for path in sorted(directory.glob("*.json")):
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        label = str(data[key_field])
        examples = [str(ex) for ex in data.get("examples", []) if str(ex).strip()]
        for ex in examples:
            pairs.append((label, ex))
            hasher.update(label.encode("utf-8"))
            hasher.update(b"\x00")
            hasher.update(ex.encode("utf-8"))
            hasher.update(b"\n")
    return pairs, hasher.hexdigest()


class CachedMatcher:
    """Loads labeled example texts, caches their L2 embeddings in .npy, and scores queries via dot product."""

    def __init__(
        self,
        *,
        examples_dir: Path,
        key_field: str,
        cache_path: Path,
        embedder: EmbedderProtocol,
    ) -> None:
        self.examples_dir = examples_dir
        self.key_field = key_field
        self.cache_path = cache_path
        self.embedder = embedder

        pairs, content_hash = _load_example_files(examples_dir, key_field)
        self.labels = [label for label, _ in pairs]
        self.texts = [text for _, text in pairs]
        self.unique_labels = sorted(set(self.labels))
        self.label_indices: dict[str, np.ndarray] = {
            lbl: np.array([i for i, x in enumerate(self.labels) if x == lbl], dtype=np.int64)
            for lbl in self.unique_labels
        }

        meta_path = cache_path.with_suffix(".meta.json")
        expected_meta = {
            "content_hash": content_hash,
            "backend": embedder.backend_name,
            "count": len(self.texts),
            "key_field": key_field,
        }

        loaded_from_cache = False
        if cache_path.is_file() and meta_path.is_file():
            try:
                with meta_path.open("r", encoding="utf-8") as fh:
                    meta = json.load(fh)
                if meta == expected_meta:
                    mat = np.load(cache_path, allow_pickle=False)
                    if mat.ndim == 2 and mat.shape[0] == len(self.texts):
                        self.matrix = np.asarray(mat, dtype=np.float32)
                        loaded_from_cache = True
            except (OSError, ValueError):
                loaded_from_cache = False

        if not loaded_from_cache:
            self.matrix = embedder.embed(self.texts)
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            np.save(cache_path, self.matrix, allow_pickle=False)
            with meta_path.open("w", encoding="utf-8") as fh:
                json.dump(expected_meta, fh, indent=2)

        self.loaded_from_cache = loaded_from_cache

    def score_labels(
        self,
        query_text: str,
        *,
        query_vec: np.ndarray | None = None,
    ) -> dict[str, float]:
        """Compute per-label similarity using top-2 mean cosine dot product."""
        if not self.texts:
            return {}
        q_vec = query_vec if query_vec is not None else self.embedder.embed([query_text])[0]
        sims = self.matrix @ q_vec  # dot product == cosine similarity on L2-normalized vectors
        scores: dict[str, float] = {}
        for lbl, idxs in self.label_indices.items():
            lbl_sims = sims[idxs]
            if lbl_sims.size >= 2:
                top_k = np.partition(lbl_sims, -2)[-2:]
                scores[lbl] = float(np.mean(top_k))
            elif lbl_sims.size == 1:
                scores[lbl] = float(lbl_sims[0])
        return scores


_MATCHER_CACHE: dict[tuple[str, str, str], CachedMatcher] = {}


def get_intent_matcher(
    *,
    embedder: EmbedderProtocol | None = None,
    intents_dir: Path = INTENTS_DIR,
    cache_path: Path = DEFAULT_INTENT_CACHE_PATH,
) -> CachedMatcher:
    emb = embedder or get_embedder()
    key = (str(intents_dir.resolve()), str(cache_path.resolve()), emb.backend_name)
    if key not in _MATCHER_CACHE:
        _MATCHER_CACHE[key] = CachedMatcher(
            examples_dir=intents_dir,
            key_field="intent",
            cache_path=cache_path,
            embedder=emb,
        )
    return _MATCHER_CACHE[key]


def get_domain_matcher(
    *,
    embedder: EmbedderProtocol | None = None,
    domains_dir: Path = DOMAINS_DIR,
    cache_path: Path | None = None,
) -> CachedMatcher:
    emb = embedder or get_embedder()
    resolved_cache = cache_path or (DEFAULT_INTENT_CACHE_PATH.parent / "domains_cache.npy")
    key = (str(domains_dir.resolve()), str(resolved_cache.resolve()), emb.backend_name)
    if key not in _MATCHER_CACHE:
        _MATCHER_CACHE[key] = CachedMatcher(
            examples_dir=domains_dir,
            key_field="agent_id",
            cache_path=resolved_cache,
            embedder=emb,
        )
    return _MATCHER_CACHE[key]


def _collapse_intent_scores(scores: Mapping[str, float]) -> dict[str, float]:
    """Collapse joke, sarcasm, and casual scores into 'no_action' taking the max similarity."""
    collapsed: dict[str, float] = {}
    for intent_name, score in scores.items():
        canonical = INTENT_COLLAPSE_MAP.get(intent_name, intent_name)
        if canonical not in collapsed or score > collapsed[canonical]:
            collapsed[canonical] = score
    return collapsed


def match_intent(
    text: str,
    *,
    embedder: EmbedderProtocol | None = None,
    thresholds: OrchestratorThresholds | None = None,
    cache_path: Path = DEFAULT_INTENT_CACHE_PATH,
    query_vec: np.ndarray | None = None,
) -> IntentMatchResult:
    """Match a chat message against intent exemplars and enforce score/gap silence thresholds."""
    cfg = thresholds or get_thresholds()
    emb = embedder or get_embedder(thresholds=cfg)
    matcher = get_intent_matcher(embedder=emb, cache_path=cache_path)

    raw_scores = matcher.score_labels(text, query_vec=query_vec)
    scores = _collapse_intent_scores(raw_scores)
    if not scores:
        return IntentMatchResult(
            top_intent=None,
            raw_top_intent="unknown",
            score=0.0,
            second_intent=None,
            second_score=0.0,
            gap=0.0,
            silenced=True,
            silence_reason="no_intent_examples",
            all_scores={},
            backend=emb.backend_name,
            is_fake=emb.is_fake,
        )

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top_lbl, top_score = ranked[0]
    second_lbl, second_score = ranked[1] if len(ranked) > 1 else (None, 0.0)
    gap = float(top_score - second_score)

    min_score = cfg.fake_intent_min_score if emb.is_fake else cfg.intent_min_score
    min_gap = cfg.fake_intent_min_gap if emb.is_fake else cfg.intent_min_gap

    silenced = False
    reason: str | None = None
    effective_intent: str | None = top_lbl

    if top_score < min_score:
        silenced = True
        effective_intent = None
        reason = f"low_score({top_score:.3f}<{min_score:.3f})"
    elif gap < min_gap:
        # Check whether both top_lbl and second_lbl are actionable intents.
        # If both are actionable (e.g. open_question vs followup), the user is unambiguously asking
        # an actionable question. Silencing only applies if a silent intent is competing within min_gap.
        if top_lbl in cfg.actionable_intents and second_lbl in cfg.actionable_intents:
            best_silent_score = max((s for lbl, s in ranked if lbl in cfg.silent_intents), default=0.0)
            silent_gap = float(top_score - best_silent_score)
            if silent_gap < min_gap:
                silenced = True
                effective_intent = None
                reason = f"small_gap({silent_gap:.3f}<{min_gap:.3f})"
            else:
                silenced = False
                reason = None
        else:
            silenced = True
            effective_intent = None
            reason = f"small_gap({gap:.3f}<{min_gap:.3f})"

    return IntentMatchResult(
        top_intent=effective_intent,
        raw_top_intent=top_lbl,
        score=round(float(top_score), 6),
        second_intent=second_lbl,
        second_score=round(float(second_score), 6),
        gap=round(gap, 6),
        silenced=silenced,
        silence_reason=reason,
        all_scores={k: round(float(v), 6) for k, v in ranked},
        backend=emb.backend_name,
        is_fake=emb.is_fake,
    )


def match_agent_domains(
    text: str,
    *,
    embedder: EmbedderProtocol | None = None,
    thresholds: OrchestratorThresholds | None = None,
    cache_path: Path | None = None,
    query_vec: np.ndarray | None = None,
) -> DomainMatchResult:
    """Match a message against configured agent domain exemplars."""
    cfg = thresholds or get_thresholds()
    emb = embedder or get_embedder(thresholds=cfg)
    matcher = get_domain_matcher(embedder=emb, cache_path=cache_path)
    scores = matcher.score_labels(text, query_vec=query_vec)
    if not scores:
        return DomainMatchResult(
            agent_scores={},
            top_agent=None,
            top_score=0.0,
            second_agent=None,
            gap=0.0,
            matched_agents=(),
            backend=emb.backend_name,
        )

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top_agent, top_score = ranked[0]
    second_agent, second_score = ranked[1] if len(ranked) > 1 else (None, 0.0)
    min_domain = cfg.fake_domain_min_score if emb.is_fake else cfg.domain_min_score
    matched = tuple(agent_id for agent_id, sc in ranked if sc >= min_domain)

    return DomainMatchResult(
        agent_scores={k: round(float(v), 6) for k, v in ranked},
        top_agent=top_agent if top_score >= min_domain else None,
        top_score=round(float(top_score), 6),
        second_agent=second_agent,
        gap=round(float(top_score - second_score), 6),
        matched_agents=matched,
        backend=emb.backend_name,
    )
