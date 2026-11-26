"""Explicitly opt-in local dry-run worker for fixture turns."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Sequence

from llm.client import LLMClient
from main import AgentServicePipeline
from orchestrator.embeddings import FakeEmbedder
from squad_loader import load_io

MessageSource = load_io("source").MessageSource
LocalScenarioSource = load_io("local_source").LocalScenarioSource
SupabaseWriter = load_io("supabase_writer").SupabaseWriter

DEFAULT_FIXTURE = Path(__file__).resolve().parent / "tests" / "scenarios" / "scenarios_v1.json"


class AgentServiceWorker:
    """Processes one batch from an existing MessageSource through the shared pipeline."""

    def __init__(self, source: MessageSource, pipeline: AgentServicePipeline) -> None:
        self.source = source
        self.pipeline = pipeline

    def run_once(self) -> list[dict[str, Any]]:
        return [
            self.pipeline.process_turn(turn, write_to_io=True)
            for turn in self.source.fetch_turns()
        ]


def build_local_worker(fixture_path: Path = DEFAULT_FIXTURE) -> AgentServiceWorker:
    """Build a fixture-only worker with all external writes disabled."""
    writer = SupabaseWriter(
        dry_run=True,
        allow_write=False,
        supabase_url="",
        service_key="",
    )
    pipeline = AgentServicePipeline(
        embedder=FakeEmbedder(),
        llm_client=LLMClient(provider="fake", fallback_order=("fake",)),
        writer=writer,
    )
    return AgentServiceWorker(LocalScenarioSource(fixture_path), pipeline)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local SquadChat agent worker (dry-run only)")
    parser.add_argument(
        "--run-local",
        action="store_true",
        help="Process the local scenario fixture once using fake routing/LLM and dry-run writes",
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        default=DEFAULT_FIXTURE,
        help="Local JSON fixture to process (requires --run-local)",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    if not args.run_local:
        print("Agent worker disabled. Pass --run-local to process a local fixture.")
        return 0

    worker = build_local_worker(args.fixture)
    for result in worker.run_once():
        print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
