# SPDX-License-Identifier: Apache-2.0
"""No content string ever appears in an emitted event."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from cpex.framework import (
    GlobalContext,
    PluginContext,
    ToolPostInvokePayload,
    ToolPreInvokePayload,
)
from hypothesis import given, settings
from hypothesis import strategies as st
from undenia.client import Client

from contextforge_undenia import UndeniaPlugin

from .conftest import MemoryTransport, plugin_config

MARK = "\u00a7mark"
# Every generated string holds a mark that no label of the connector contains.
secret = st.text(max_size=40).map(lambda s: f"{s}{MARK}{s}")
values = st.recursive(
    secret | st.integers() | st.floats() | st.none() | st.booleans(),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(secret, inner, max_size=3),
    max_leaves=8,
)


@settings(max_examples=150, deadline=None)
@given(
    args=st.dictionaries(secret, values, max_size=3),
    text=secret,
    structured=values,
    user=secret,
    request_id=secret,
    failed=st.booleans(),
)
def test_no_content_leaks(
    args: dict[str, Any], text: str, structured: Any, user: str, request_id: str, failed: bool
) -> None:
    transport = MemoryTransport()
    client = Client(agent_id="contextforge", transport=transport, flush_interval=0.001)
    plugin = UndeniaPlugin(plugin_config(), client=client, environ={})
    metadata = {
        "tool": {"integration_type": text, "original_name": "t", "description": text},
        "gateway": {"slug": "g", "url": f"https://h.test/{text}", "auth_value": text},
    }
    ctx = PluginContext(
        global_context=GlobalContext(request_id=request_id, user=user, metadata=metadata)
    )
    result = {
        "content": [{"type": "text", "text": text}],
        "structuredContent": structured,
        "isError": failed,
    }

    async def run() -> None:
        await plugin.tool_pre_invoke(ToolPreInvokePayload(name="t", args=args), ctx)
        await plugin.tool_post_invoke(ToolPostInvokePayload(name="t", result=result), ctx)

    asyncio.run(run())
    assert client.close(5.0)
    assert plugin.stats.errors == 0
    assert len(transport.events) == 2
    assert MARK not in json.dumps(transport.events, ensure_ascii=False)
