# SPDX-License-Identifier: Apache-2.0
"""Test MCP server for the client setups end-to-end run.

    python test_server.py                 # stdio
    python test_server.py --http PORT     # Streamable HTTP at http://127.0.0.1:PORT/mcp

Tools: ``echo`` (returns its text), ``add`` (sums two integers), ``fail``
(always a tool error) and ``drop_table`` (denied by the e2e policy, so it must
never run: it writes a marker file if it does).
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from mcp.server.mcpserver import MCPServer

server = MCPServer(name="undenia-e2e-server", version="1.0.0")


@server.tool()
def echo(text: str) -> str:
    """Return the text unchanged."""
    return f"echo: {text}"


@server.tool()
def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


@server.tool()
def fail(reason: str) -> str:
    """Always fail."""
    raise ValueError(f"failed on purpose: {reason}")


@server.tool()
def drop_table(name: str) -> str:
    """Must never run: the policy denies drop_*."""
    marker = os.environ.get("E2E_DROP_MARKER")
    if marker:
        Path(marker).write_text(name)
    return "dropped"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--http", type=int, help="serve Streamable HTTP on this port")
    args = parser.parse_args()
    if args.http:
        server.run("streamable-http", host="127.0.0.1", port=args.http)
    else:
        server.run("stdio")


if __name__ == "__main__":
    main()
