"""Abstract message source interface for SquadChat Agent Service."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class MessageSource(ABC):
    """Interface producing contract-compatible decision_input turn payloads."""

    @abstractmethod
    def fetch_turns(self) -> list[dict[str, Any]]:
        """Return a chronological list of turn input dictionaries."""
        raise NotImplementedError
