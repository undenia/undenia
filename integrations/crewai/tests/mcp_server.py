# SPDX-License-Identifier: Apache-2.0
"""A tiny stdio MCP server used by the integration tests: one ``echo_words`` tool."""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

server = FastMCP("notes")


@server.tool()  # type: ignore[untyped-decorator]
def echo_words(text: str) -> str:
    """Count the words of a text, on an MCP server."""
    return f"MCP-RESULT-MARK {len(text.split())} words"


if __name__ == "__main__":
    server.run("stdio")
