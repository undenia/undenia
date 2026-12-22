# SPDX-License-Identifier: Apache-2.0
"""Tools from a real MCP server through langchain-mcp-adapters (stdio, no network)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from langchain_mcp_adapters.client import MultiServerMCPClient
from undenia.client import content_sha256

from langchain_undenia import UndeniaCallbackHandler, get_mcp_tools

from .conftest import MemoryTransport, events_of

SERVER = Path(__file__).with_name("mcp_server.py")


async def test_mcp_tools_carry_their_server(
    handler: UndeniaCallbackHandler, transport: MemoryTransport
) -> None:
    client = MultiServerMCPClient(
        {"hr": {"command": sys.executable, "args": [str(SERVER)], "transport": "stdio"}}
    )
    tools = await get_mcp_tools(client)
    (salary,) = tools
    result = await salary.ainvoke({"employee": "alice"}, config={"callbacks": [handler]})
    assert "ZQXSALARY" in str(result)
    call, done = events_of(handler, transport)
    assert call["kind"] == "mcp.call" and done["kind"] == "mcp.result"
    assert call["data"]["server"] == done["data"]["server"] == "hr"
    assert call["data"]["tool"] == "salary"
    assert call["data"]["args_sha256"] == content_sha256({"employee": "alice"})
    assert b"alice" not in transport.wire and b"ZQXSALARY" not in transport.wire


async def test_get_mcp_tools_rejects_other_objects() -> None:
    bad: Any = object()
    with pytest.raises(TypeError):
        await get_mcp_tools(bad)
