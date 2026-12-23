# SPDX-License-Identifier: Apache-2.0
"""Property tests: whatever the settings, the setup never writes a secret and
leaves nothing that bypasses the gateway."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import setup_gemini as sg
from tests.conftest import fake_mcp_config

GW = "http://127.0.0.1:8787"
names = st.from_regex(r"[a-z][a-z0-9-]{0,12}", fullmatch=True)
words = st.text(alphabet=st.characters(blacklist_categories=("Cs", "Cc")), min_size=1, max_size=20)
secret = st.from_regex(r"[A-Za-z0-9]{24,40}", fullmatch=True)
header_names = st.sampled_from(["Authorization", "X-Api-Key", "x-goog-api-key", "API-KEY"])


@settings(
    max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    stdio=st.dictionaries(names, st.lists(words, max_size=4), max_size=4),
    remote=st.dictionaries(names, st.tuples(header_names, secret, st.booleans()), max_size=3),
    token=secret,
    rotated=st.booleans(),
    otel=st.booleans(),
)
def test_install_routes_everything_and_writes_no_secret(
    tmp_path_factory: object,
    stdio: dict[str, list[str]],
    remote: dict[str, tuple[str, str, bool]],
    token: str,
    rotated: bool,
    otel: bool,
) -> None:
    home = Path(str(tmp_path_factory.mktemp("gemini")))  # type: ignore[attr-defined]
    servers: dict[str, object] = {}
    for name, argv in stdio.items():
        servers[name] = {"command": "server-bin", "args": argv}
    for name, (header, credential, sse) in remote.items():
        if name in stdio:
            continue
        servers[name] = {
            "url" if sse else "httpUrl": f"https://mcp.example.com/{name}",
            "headers": {header: f"Bearer {credential}"},
        }
    path = home / "settings.json"
    path.write_text(json.dumps({"mcpServers": servers, "telemetry": {"enabled": True}}))
    args = argparse.Namespace(
        settings=path,
        gateway=GW,
        upstream="gemini",
        model=None,
        http=[n for n in remote if n not in stdio],
        skip=[],
        gateway_bin="undenia-gateway",
        rotated_path=str(home / "token") if rotated else None,
        otel=otel,
        otlp_endpoint=None,
        dry_run=False,
    )
    # The token is in the environment of the real setup; it must never be read.
    assert sg.cmd_install(args, fake_mcp_config()) == 0
    text = path.read_text()
    assert token not in text
    for name, (_, credential, _) in remote.items():
        if name not in stdio:
            assert credential not in text
    written = json.loads(text)
    assert sg.check_settings(written, GW, otel=otel) == []
    for name, argv in stdio.items():
        assert written["mcpServers"][name]["args"][-len(argv) - 1 :] == ["server-bin", *argv]


@given(st.text(max_size=200))
def test_strip_json_comments_never_crashes_on_text_without_comment_openers(text: str) -> None:
    clean = text.replace("/", "")
    assert sg.strip_json_comments(clean) == (clean, False)
