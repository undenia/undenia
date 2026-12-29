# SPDX-License-Identifier: Apache-2.0
"""AutoGPT through a real gateway: nothing it handles is in the export.

Needs Docker and the gateway binaries (``UNDENIA_BIN_DIR``). The end-to-end
script (``e2e/run.py``) checks what is recorded; this property test looks for
generated texts, which are also the arguments and results of the tools and the
answers.
"""

from __future__ import annotations

import json
import os
import shutil

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import autogpt
import fakes
import harness

# Text on one line; the words around it keep a generated value from matching a
# hash or an id. AutoGPT gives a meaning to {{ }}.
TEXT = st.text(
    alphabet=st.characters(
        codec="utf-8", categories=("L", "N", "P", "S", "Zs"), exclude_characters="{}"
    ),
    min_size=4,
    max_size=40,
).map(lambda s: f"secret {s} end")


@pytest.mark.gateway
def test_no_content_ever_reaches_the_chain() -> None:
    bins = harness.bin_dir()
    if bins is None or shutil.which("docker") is None:
        pytest.skip("needs Docker, undenia-gateway and undenia-verify (UNDENIA_BIN_DIR)")
    key = "provider-key-TEST-0086"
    provider, mcp = fakes.provider(key), fakes.mcp_server()
    gateway = harness.Gateway(
        bins, provider.server_address[1], key, mcp.server_address[1], autogpt.host_address()
    )
    token = gateway.token("autogpt-prod")
    ref = autogpt.image(os.environ.get("AUTOGPT_VERSION", "tested"))
    secrets: list[str] = []
    env = autogpt.environment(gateway.url, token)
    with gateway, autogpt.AutoGPT(ref, env, gateway.cert) as app:
        claude = app.credential(token, "anthropic")
        url = f"{gateway.url}/mcp/records"
        stored = app.mcp_credential(url, token)
        lookup = app.mcp_tools(url)[0]

        @settings(max_examples=5, deadline=None)
        @given(text=TEXT)
        def one(text: str) -> None:
            assert app.ask_block("claude-haiku-4-5-20251001", claude, text)
            assert app.call_tool(url, stored, lookup, text)
            secrets.append(text)

        one()

    export = gateway.export()
    rust, py, output = gateway.verify(export)
    assert rust, output
    assert py, output
    kinds = [e["kind"] for e in harness.events(export)]
    assert kinds.count("mcp.call") == len(secrets) > 0
    assert kinds.count("llm.request") >= len(secrets)
    raw = export.read_bytes()
    for value in secrets:
        assert value.encode() not in raw, value
        assert json.dumps(value).encode() not in raw, value
        assert json.dumps(value, ensure_ascii=False).encode() not in raw, value
    gateway.cleanup()
