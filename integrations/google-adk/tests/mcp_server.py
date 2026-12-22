# SPDX-License-Identifier: Apache-2.0
"""A tiny MCP server over stdio, for the integration tests (mcp 1.x and 2.x)."""

from __future__ import annotations

try:  # mcp >= 2
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # pragma: no cover - mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server  # type: ignore[no-redef,attr-defined,unused-ignore]

server = _Server("notes")


@server.tool()
def search_notes(query: str) -> str:
    """Search the notes."""
    return "MCP-RESULT-MARK-6620 for " + query


if __name__ == "__main__":
    server.run()
