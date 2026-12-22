# SPDX-License-Identifier: Apache-2.0
"""Property tests: whatever the configuration, the setup never writes a secret
and leaves nothing that bypasses the gateway."""

from __future__ import annotations

import argparse
from pathlib import Path

import tomlkit
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import setup_codex as sc
from tests.conftest import fake_mcp_config

GW = "http://127.0.0.1:8787"
names = st.from_regex(r"[a-z][a-z0-9_]{0,12}", fullmatch=True)
words = st.text(alphabet=st.characters(blacklist_categories=("Cs", "Cc")), min_size=1, max_size=20)
secret = st.from_regex(r"[A-Za-z0-9]{24,40}", fullmatch=True)


@settings(
    max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    stdio=st.dictionaries(names, st.lists(words, max_size=4), max_size=4),
    http=st.dictionaries(names, secret, max_size=3),
    token=secret,
)
def test_install_routes_everything_and_writes_no_secret(
    tmp_path_factory: object, stdio: dict[str, list[str]], http: dict[str, str], token: str
) -> None:
    home = Path(str(tmp_path_factory.mktemp("codex")))  # type: ignore[attr-defined]
    doc = tomlkit.document()
    servers = tomlkit.table()
    for name, argv in stdio.items():
        servers[name] = {"command": "server-bin", "args": argv}
    for name, credential in http.items():
        if name in stdio:
            continue
        servers[name] = {
            "url": f"https://mcp.example.com/{name}",
            "http_headers": {"Authorization": f"Bearer {credential}"},
        }
    doc["mcp_servers"] = servers
    (home / "config.toml").write_text(tomlkit.dumps(doc))
    args = argparse.Namespace(
        codex_home=home,
        gateway=GW,
        upstream="openai",
        model=None,
        http=[n for n in http if n not in stdio],
        skip=[],
        gateway_bin="undenia-gateway",
        rotated_path=str(home / "token"),
        otel=True,
        dry_run=False,
    )
    # The token is in the environment of the real setup; it must never be read.
    assert sc.cmd_install(args, fake_mcp_config()) == 0
    text = (home / "config.toml").read_text()
    assert token not in text
    for name, credential in http.items():
        if name not in stdio:
            assert credential not in text
    written = tomlkit.parse(text).unwrap()
    assert sc.check_config(written, GW, otel=True) == []
    for name, argv in stdio.items():
        assert written["mcp_servers"][name]["args"][-len(argv) - 1 :] == ["server-bin", *argv]
