# SPDX-License-Identifier: Apache-2.0
"""A Streamable HTTP MCP server on 127.0.0.1:9100/mcp, for the CI run of the Dify example.

It sits behind undenia-gateway (``mcp.servers``, name ``notes``), which records
every call to it. Two tools: ``echo`` and ``explode`` (always fails).
"""

import os

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP

PORT = int(os.environ.get("MCP_SERVER_PORT", "9100"))
server = FastMCP("notes", host="127.0.0.1", port=PORT)


@server.tool()
def echo(text: str) -> str:
    """Return the text unchanged."""
    return f"echo: {text} MCP-RESULT-MARK-5150"


@server.tool()
def explode(text: str) -> str:
    """Always fail."""
    raise RuntimeError(f"explode failed on {text} MCP-ERROR-MARK-6262")


server.run("streamable-http")
