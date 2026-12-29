# SPDX-License-Identifier: Apache-2.0
"""A stdio MCP server with one ``lookup_invoice`` tool, for the MCP captures.

``INVOICE_OFFLINE=1`` makes the tool raise (the server answers with an
``isError`` result). Runs on mcp 1.x (``FastMCP``) and 2.x (``MCPServer``).
"""

from __future__ import annotations

import os

try:
    from mcp.server.mcpserver import MCPServer as Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as Server  # type: ignore[no-redef]

server = Server("invoice-ledger")


@server.tool()
def lookup_invoice(query: str) -> str:
    """Look an invoice up."""
    if os.environ.get("INVOICE_OFFLINE") == "1":
        raise RuntimeError("CANARY-TOOLERROR-7604 ledger offline")
    return f"CANARY-RESULT-7603 for {query}"


if __name__ == "__main__":
    server.run()
