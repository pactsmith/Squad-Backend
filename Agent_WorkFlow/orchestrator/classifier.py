"""Classifier stub for future SetFit / supervised intent fine-tuning.

This module intentionally does no ML inference yet. Once enough SquadChat shadow logs
are collected and human-labeled, a lightweight SetFit classifier can plug into
`SetFitClassifierStub.predict()` before the embedding centroid/exemplar matcher.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ClassifierPrediction:
    intent: str | None
    confidence: float
    backend: str = "stub"
    available: bool = False


class SetFitClassifierStub:
    """Placeholder classifier returning unavailable until a trained SetFit model is provided."""

    def __init__(self, model_path: str | None = None) -> None:
        self.model_path = model_path
        self.is_loaded = False

    def predict(self, text: str, context: dict[str, Any] | None = None) -> ClassifierPrediction:
        return ClassifierPrediction(
            intent=None,
            confidence=0.0,
            backend="stub",
            available=False,
        )
