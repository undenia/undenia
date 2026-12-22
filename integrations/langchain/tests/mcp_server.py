# SPDX-License-Identifier: Apache-2.0
"""A tiny MCP server over stdio, used by test_mcp.py (run as a subprocess)."""

from mcp.server.fastmcp import FastMCP

server = FastMCP("hr")


@server.tool()
def salary(employee: str) -> str:
    """Return the salary of an employee."""
    return f"{employee} earns ZQXSALARY"


if __name__ == "__main__":
    server.run("stdio")
