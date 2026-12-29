# SPDX-License-Identifier: Apache-2.0
"""Tool calls through both gateways: no argument or result is in the export.

Needs Docker and the gateway binaries (``UNDENIA_BIN_DIR``). The end-to-end
script (``e2e/run.py``) checks what is recorded; this property test looks for
generated arguments, which the fake server repeats in its results.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from mcp.types import TextContent

import docker_mcp
import harness

# The words around the text keep a generated value from matching a hash or an id.
TEXT = st.text(
    alphabet=st.characters(codec="utf-8", categories=("L", "N", "P", "S", "Zs")),
    min_size=4,
    max_size=40,
).map(lambda s: f"secret {s} end")


@pytest.mark.gateway
def test_no_content_ever_reaches_the_chain(tmp_path: Path) -> None:
    bins = harness.bin_dir()
    if bins is None or shutil.which("docker") is None:
        pytest.skip("needs Docker, undenia-gateway and undenia-verify (UNDENIA_BIN_DIR)")
    docker_mcp.build_server()
    secrets: list[str] = []

    async def call(url: str, token: str, values: list[str]) -> None:
        async with docker_mcp.client(url, token) as session:
            for value in values:
                result = await session.call_tool(docker_mcp.LOOKUP, {"id": value})
                assert isinstance(result.content[0], TextContent)
                assert result.content[0].text.endswith(value)

    with docker_mcp.DockerMcp(
        docker_mcp.image(os.environ.get("DOCKER_MCP_VERSION", "tested")), tmp_path, "docker-TEST"
    ) as upstream:
        gateway = harness.Gateway(bins, docker_mcp.mcp_block(upstream.port), "docker-TEST")
        token = gateway.token("assistant-alice")
        with gateway:

            @settings(max_examples=5, deadline=None)
            @given(values=st.lists(TEXT, min_size=1, max_size=4))
            def one(values: list[str]) -> None:
                asyncio.run(call(f"{gateway.url}/mcp/docker", token, values))
                secrets.extend(values)

            one()

    export = gateway.export()
    rust, py, output = gateway.verify(export)
    assert rust, output
    assert py, output
    calls = [e for e in harness.events(export) if e["kind"] == "mcp.call"]
    assert len(calls) == len(secrets) > 0
    raw = export.read_bytes()
    for value in secrets:
        assert value.encode() not in raw, value
        assert json.dumps(value).encode() not in raw, value
        assert json.dumps(value, ensure_ascii=False).encode() not in raw, value
    gateway.cleanup()
