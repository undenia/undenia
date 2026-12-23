# SPDX-License-Identifier: Apache-2.0
"""A fake MCP server over Streamable HTTP on loopback (``/mcp``).

Run as ``python fake_mcp.py <port>``. Two tools:

* ``lookup_invoice`` answers :data:`RESULT_TEXT` (a canary the tests look for
  in every export);
* ``void_invoice`` always fails with a message holding a canary.
"""

from __future__ import annotations

import sys

from mcp.server.fastmcp import FastMCP

RESULT_TEXT = "CANARY-RESULT-5521 invoice 77 is unpaid"
ERROR_TEXT = "CANARY-TOOLERROR-5522 ledger locked"


def build(port: int) -> FastMCP:
    server = FastMCP("records", host="127.0.0.1", port=port, stateless_http=True)

    @server.tool()
    def lookup_invoice(invoice: str) -> str:
        """Look up the status of an invoice by its number."""
        return f"{RESULT_TEXT} ({len(invoice)})"

    @server.tool()
    def void_invoice(invoice: str) -> str:
        """Void an invoice by its number."""
        raise RuntimeError(f"{ERROR_TEXT} ({len(invoice)})")

    return server


if __name__ == "__main__":
    build(int(sys.argv[1])).run("streamable-http")
