"""Read-only GitHub tool stub for SquadChat Agent Service (no network calls or mutations)."""

from __future__ import annotations

from typing import Any, Mapping

from tools.registry import ToolRegistry, ToolSpec


def get_open_prs_stub(params: Mapping[str, Any]) -> dict[str, Any]:
    repo = str(params.get("repo") or "pactsmith/Squad")
    return {
        "stub": True,
        "read_only": True,
        "repo": repo,
        "open_prs": [],
        "note": "Read-only offline GitHub stub; live GitHub API not connected.",
    }


def get_recent_commits_stub(params: Mapping[str, Any]) -> dict[str, Any]:
    repo = str(params.get("repo") or "pactsmith/Squad")
    return {
        "stub": True,
        "read_only": True,
        "repo": repo,
        "commits": [],
        "note": "Read-only offline GitHub stub; live GitHub API not connected.",
    }


def register_github_read_only_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="github_list_open_prs",
            description="Read-only stub to list open pull requests in a connected repository.",
            read_only=True,
            handler=get_open_prs_stub,
        )
    )
    registry.register(
        ToolSpec(
            name="github_recent_commits",
            description="Read-only stub to inspect recent commit titles on a branch.",
            read_only=True,
            handler=get_recent_commits_stub,
        )
    )
