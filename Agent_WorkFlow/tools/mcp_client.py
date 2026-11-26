"""Read-only MCP client stub for SquadChat Agent Service (no external server calls)."""

from __future__ import annotations

from typing import Any, Mapping

from tools.registry import DestructiveToolError, ToolRegistry, ToolSpec

_WRITE_OPERATIONS = ("delete", "write", "create", "update", "drop", "truncate", "push")


class MCPClientStub:
    """Offline read-only MCP client stub."""

    def __init__(self, server_name: str = "squadchat-readonly-stub") -> None:
        self.server_name = server_name

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "mcp_get_service_health",
                "read_only": True,
                "server": self.server_name,
            }
        ]

    def call_tool(self, tool_name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
        low = tool_name.lower()
        if any(op in low for op in _WRITE_OPERATIONS):
            raise DestructiveToolError(f"MCP write/destructive tool blocked: {tool_name}")
        return {
            "stub": True,
            "read_only": True,
            "server": self.server_name,
            "tool": tool_name,
            "arguments": dict(arguments or {}),
            "result": "Offline MCP read-only stub response.",
        }


def register_mcp_read_only_tools(registry: ToolRegistry) -> None:
    client = MCPClientStub()
    registry.register(
        ToolSpec(
            name="mcp_get_service_health",
            description="Read-only MCP stub returning offline health metadata.",
            read_only=True,
            handler=lambda params: client.call_tool("mcp_get_service_health", params),
        )
    )
