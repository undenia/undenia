# SPDX-License-Identifier: Apache-2.0
"""Flowise through a real gateway: nothing it handles is in the export.

Needs Docker and the gateway binaries (``UNDENIA_BIN_DIR``). The end-to-end
script (``e2e/run.py``) checks what is recorded; this property test looks for
generated questions, which are also the arguments and results of the tools and
the answers.
"""

from __future__ import annotations

import json
import os
import shutil

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import fakes
import flowise
import harness

# Text on one line; the words around it keep a generated value from matching a
# hash or an id. Flowise gives a meaning to {{ }}.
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
    key = "provider-key-TEST-0087"
    provider, mcp = fakes.provider(key), fakes.mcp_server()
    gateway = harness.Gateway(bins, provider.server_address[1], key, mcp.server_address[1])
    token = gateway.token("flowise-prod")
    ref = flowise.image(os.environ.get("FLOWISE_VERSION", "tested"))
    secrets: list[str] = []
    with gateway, flowise.Flowise(ref, flowise.environment(gateway.url, token)) as app:
        model = {"modelName": "gpt-e2e", "streaming": True}
        flow = app.agentflow(
            model, app.credential(token), flowise.mcp_config(gateway.url), fakes.TOOLS
        )

        @settings(max_examples=10, deadline=None)
        @given(question=TEXT)
        def one(question: str) -> None:
            assert app.ask(flow, question)
            secrets.append(question)

        one()

    export = gateway.export()
    rust, py, output = gateway.verify(export)
    assert rust, output
    assert py, output
    calls = [e for e in harness.events(export) if e["kind"] in ("llm.request", "mcp.call")]
    assert len(calls) == 5 * len(secrets) > 0
    raw = export.read_bytes()
    for value in secrets:
        assert value.encode() not in raw, value
        assert json.dumps(value).encode() not in raw, value
        assert json.dumps(value, ensure_ascii=False).encode() not in raw, value
    gateway.cleanup()
