"""Read-only tool registry for SquadChat Agent Service.

Destructive or write operations are explicitly prohibited.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

_FORBIDDEN_VERBS = (
    "delete",
    "drop",
    "truncate",
    "update",
    "insert",
    "write",
    "push",
    "merge",
    "force",
    "rm",
    "exec",
    "kill",
)


class DestructiveToolError(PermissionError):
    """Raised when a caller attempts to register or execute a non-read-only tool."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    read_only: bool
    handler: Callable[[Mapping[str, Any]], dict[str, Any]]


class ToolRegistry:
    """Registry holding strictly read-only tool stubs."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if not spec.read_only:
            raise DestructiveToolError(f"Tool '{spec.name}' is not read_only=True")
        low = spec.name.lower()
        if any(verb in low.split("_") for verb in _FORBIDDEN_VERBS):
            raise DestructiveToolError(f"Tool name '{spec.name}' implies a destructive action")
        self._tools[spec.name] = spec

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": t.name,
                "description": t.description,
                "read_only": t.read_only,
            }
            for t in self._tools.values()
        ]

    def execute(self, name: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        spec = self._tools.get(name)
        if spec is None:
            low = name.lower()
            if any(v in low for v in _FORBIDDEN_VERBS):
                raise DestructiveToolError(f"Destructive action blocked: {name}")
            raise KeyError(f"Unknown read-only tool: {name}")
        if not spec.read_only:
            raise DestructiveToolError(f"Destructive tool execution blocked: {name}")
        return spec.handler(params or {})
