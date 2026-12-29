# SPDX-License-Identifier: Apache-2.0
"""The real Bifrost in front of a real gateway: no content is in the export.

Runs when ``BIFROST_VERSION`` (lowest, tested or latest) is set; needs Docker
and the gateway binaries (``UNDENIA_BIN_DIR``). The fakes repeat what they
receive, so each generated text is searched for in requests and answers.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e"))

import fakes
import harness
from bifrost import Bifrost, image

KEY = "provider-key-TEST-0090"
# The words around a generated value keep it from matching a hash or an id.
TEXT = (
    st.text(st.characters(codec="utf-8", exclude_categories=("Cs", "Cc")), min_size=4, max_size=60)
    .filter(lambda s: len(s.strip()) >= 4)
    .map(lambda s: f"secret {s} end")
)


@pytest.mark.gateway
def test_no_content_ever_reaches_the_chain() -> None:
    bins, version = harness.bin_dir(), os.environ.get("BIFROST_VERSION")
    if bins is None or not version:
        pytest.skip("needs BIFROST_VERSION, Docker and the gateway binaries")
    provider, mcp = fakes.provider(KEY), fakes.mcp_server()
    gateway = harness.Gateway(bins)
    token = gateway.token("bifrost-tests")
    env = {
        "OPENAI_API_KEY": KEY,
        "UNDENIA_OTLP_URL": f"{gateway.url}/v1/otlp/traces",
        "UNDENIA_AUTHORIZATION": f"Bearer {token}",
    }
    urls = [f"http://127.0.0.1:{s.server_address[1]}" for s in (provider, mcp)]
    seen: list[str] = []

    try:
        with gateway, Bifrost(image(version), urls[0], f"{urls[1]}/mcp", env, "sk-bf-t") as bf:

            @settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow])
            @given(text=TEXT, note=TEXT, stream=st.booleans(), tool=st.sampled_from(fakes.TOOLS))
            def one(text: str, note: str, stream: bool, tool: str) -> None:
                assert bf.chat(text, stream=stream)[0] == 200
                assert bf.tool(tool, note)[0] == 200
                seen.extend([text, note])

            one()
            bf.stop()  # sends the last spans
        export = gateway.export()
        rust, py, output = gateway.verify(export)
        assert rust, output
        assert py, output
        declared = harness.declared(harness.events(export), "bifrost")
        assert len(declared) == 2 * len(seen)
        raw = export.read_bytes()
        for value in seen:
            assert value.encode() not in raw, value
            assert json.dumps(value).encode() not in raw, value
            assert json.dumps(value, ensure_ascii=False).encode() not in raw, value
    finally:
        gateway.cleanup()
        provider.shutdown()
        mcp.shutdown()
