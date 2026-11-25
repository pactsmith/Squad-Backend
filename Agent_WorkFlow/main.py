"""Entrypoint scaffold for the SquadChat Agent Service."""

from __future__ import annotations

import sys
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parent
    print(f"SquadChat Agent Service initialized at {root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
