# SPDX-License-Identifier: Apache-2.0
"""A tiny stdio MCP server used by the integration tests."""

from __future__ import annotations

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP  # type: ignore[no-redef,attr-defined,unused-ignore]

server = FastMCP("notes")


@server.tool()  # type: ignore[untyped-decorator,unused-ignore]
def lookup(key: str) -> str:
    """Return the note stored under a key."""
    if key == "missing":
        raise ValueError("no such note")
    return f"note for {key}: MCP-RESULT-MARK"


if __name__ == "__main__":
    server.run()
