# SPDX-License-Identifier: Apache-2.0
"""Integration tests with the real agentgateway binary and a real undenia-gateway.

Run with ``AGW_BIN`` (agentgateway release binary, ``e2e/install_agentgateway.sh``)
and ``UNDENIA_BIN_DIR`` (``undenia-gateway``, ``undenia-verify``):

    AGW_BIN=/tmp/agw/agentgateway UNDENIA_BIN_DIR=../../target/debug \\
      uv run --no-sync pytest --no-cov -m agentgateway
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import threading
import time
import urllib.request
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import checks
import fakes
import harness
import run
import scenario
from tests.conftest import SPANS, fixture_versions

pytestmark = pytest.mark.agentgateway


def env_for_validation() -> dict[str, str]:
    return {
        "UNDENIA_OTLP_HOST": "127.0.0.1:1",
        "UNDENIA_TOKEN": "ugw1.e30.validation-only",
        "BILLING_MCP_URL": "http://127.0.0.1:2/mcp",
        "PLANNER_A2A_HOST": "127.0.0.1:3",
        "OPENAI_API_KEY": "validation-only",
        "BILLING_BOT_KEY_SHA256": hashlib.sha256(b"validation-only").hexdigest(),
        "UNDENIA_GATEWAY_URL": "http://127.0.0.1:4",
        "UNDENIA_GATEWAY_HOST": "127.0.0.1:4",
        "UNDENIA_TOKEN_MCP": "ugw1.e30.validation-only",
        "UNDENIA_TOKEN_MODELS": "ugw1.e30.validation-only",
    }


@pytest.mark.parametrize(
    "path",
    [
        harness.CONFIG / "undenia-tracing.yaml",
        harness.CONFIG / "undenia-tracing-content.yaml",
        harness.EXAMPLES / "otel" / "config.yaml",
        harness.EXAMPLES / "chain" / "config.yaml",
    ],
    ids=lambda p: f"{p.parent.name}/{p.name}",
)
def test_shipped_files_validate(agw_bin: str, tmp_path: Path, path: Path) -> None:
    agw = harness.Agentgateway(
        f"bin:{agw_bin}", tmp_path, "validate", checks.load_yaml(path), env_for_validation()
    )
    out = agw.validate()
    assert out.returncode == 0, out.stdout + out.stderr


def test_missing_variable_is_refused(agw_bin: str) -> None:
    # A forgotten UNDENIA_TOKEN stops agentgateway at startup instead of
    # exporting without authentication.
    env = {k: v for k, v in {**os.environ, **env_for_validation()}.items() if k != "UNDENIA_TOKEN"}
    out = subprocess.run(
        [agw_bin, "--validate-only", "-f", str(harness.CONFIG / "undenia-tracing.yaml")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode != 0
    assert "UNDENIA_TOKEN" in out.stdout + out.stderr


@pytest.mark.parametrize("name", scenario.SETUPS)
def test_setup_end_to_end(agw_bin: str, bin_dir: Path, tmp_path: Path, name: str) -> None:
    version = run.agw_version(f"bin:{agw_bin}")
    assert run.run_setup(name, f"bin:{agw_bin}", bin_dir, tmp_path, version) == []


@pytest.fixture
def otel_setup(agw_bin: str, bin_dir: Path, tmp_path: Path) -> Iterator[scenario.Setup]:
    s = scenario.Setup("otel-content", f"bin:{agw_bin}", bin_dir, tmp_path)
    yield s
    s.close()


@pytest.fixture
def chain_setup(agw_bin: str, bin_dir: Path, tmp_path: Path) -> Iterator[scenario.Setup]:
    s = scenario.Setup("chain", f"bin:{agw_bin}", bin_dir, tmp_path)
    yield s
    s.close()


CONTENT = st.text(
    alphabet=st.characters(codec="utf-8", exclude_categories=("Cs", "Cc")), min_size=6, max_size=48
)


def forms(value: str) -> dict[str, str]:
    """The string in clear, JSON-escaped and ASCII JSON-escaped."""
    return {
        "raw": value,
        "json": json.dumps(value, ensure_ascii=False)[1:-1],
        "ascii": json.dumps(value)[1:-1],
    }


def assert_no_leak(raw: bytes, sent: list[str]) -> None:
    for value in sent:
        found = checks.leaks(raw, forms(value))
        assert not found, f"{value!r} found in clear ({found})"


@pytest.mark.parametrize("name", ["otel-content", "chain"])
def test_no_content_reaches_the_chain(
    agw_bin: str, bin_dir: Path, tmp_path: Path, name: str
) -> None:
    """Property: random prompts, tool arguments and A2A messages never appear in clear."""
    setup = scenario.Setup(name, f"bin:{agw_bin}", bin_dir, tmp_path)
    sent: list[str] = []
    try:
        setup.start()
        client = setup.client()
        client.mcp_initialize("/mcp")

        @settings(
            max_examples=8,
            deadline=None,
            suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
        )
        @given(prompt=CONTENT, arg=CONTENT, ask=CONTENT)
        def send(prompt: str, arg: str, ask: str) -> None:
            tag = uuid.uuid4().hex[:8]
            prompt, arg, ask = f"p{tag}{prompt}", f"a{tag}{arg}", f"q{tag}{ask}"
            assert client.chat("gpt-test", prompt)[0] == 200
            assert "result" in client.call_tool("/mcp", "lookup_invoice", {"invoice_id": arg})
            if name != "chain":
                assert client.a2a_send("/a2a", ask, f"ctx-{tag}")[0] == 200
            sent.extend([prompt, arg, ask] if name != "chain" else [prompt, arg])

        send()
        setup.stop()
        assert setup.gateway is not None
        raw = setup.gateway.export()
        events = checks.calls(checks.load_events(raw))
        assert len(events) >= 4 * 8  # every call recorded
        assert_no_leak(raw, sent)
        assert_no_leak(setup.gateway.logs(), sent)
        assert_no_leak(raw, list(fakes.MARKS.values()))
    finally:
        setup.close()


# --- failure isolation (default setup: spans exported after the fact) ---------------


def timed_traffic(client: harness.Client, n: int = 10) -> list[float]:
    client.mcp_initialize("/mcp")
    durations = []
    for i in range(n):
        t0 = time.monotonic()
        assert client.chat("gpt-test", f"prompt {i}")[0] == 200
        assert "result" in client.call_tool("/mcp", "lookup_invoice", {"invoice_id": str(i)})
        durations.append(time.monotonic() - t0)
    return durations


def blackhole() -> tuple[socket.socket, int]:
    """A TCP port that accepts connections and never answers."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(64)
    conns: list[socket.socket] = []

    def accept() -> None:
        while True:
            try:
                conns.append(srv.accept()[0])
            except OSError:
                return

    threading.Thread(target=accept, daemon=True).start()
    return srv, int(srv.getsockname()[1])


@pytest.mark.parametrize("failure", ["unreachable", "blackhole", "token-refused"])
def test_undenia_failure_never_breaks_or_slows_agentgateway(
    agw_bin: str, bin_dir: Path, tmp_path: Path, failure: str
) -> None:
    hole: socket.socket | None = None
    overrides: dict[str, str] = {}
    if failure == "unreachable":
        overrides["UNDENIA_OTLP_HOST"] = f"127.0.0.1:{harness.free_port()}"
    elif failure == "blackhole":
        hole, port = blackhole()
        overrides["UNDENIA_OTLP_HOST"] = f"127.0.0.1:{port}"
    else:
        overrides["UNDENIA_TOKEN"] = "ugw1.e30.refused-by-the-gateway"
    setup = scenario.Setup(
        "otel-content", f"bin:{agw_bin}", bin_dir, tmp_path, env_overrides=overrides
    )
    try:
        setup.start()
        durations = timed_traffic(setup.client())
        # The fake upstreams answer at once: a call waiting on the exporter
        # would take seconds.
        assert max(durations) < 1.0, durations
        setup.stop()
        assert setup.gateway is not None
        assert checks.calls(checks.load_events(setup.gateway.export())) == []
    finally:
        setup.close()
        if hole is not None:
            hole.close()


def test_gateway_back_after_an_outage(otel_setup: scenario.Setup) -> None:
    """Spans of calls made while undenia-gateway restarts are retried or lost, calls succeed."""
    otel_setup.start()
    gw = otel_setup.gateway
    assert gw is not None and gw.proc is not None
    harness.stop(gw.proc)
    gw.proc = None
    durations = timed_traffic(otel_setup.client(), n=3)
    assert max(durations) < 1.0
    gw.start()
    client = otel_setup.client()
    client.mcp_initialize("/mcp")
    assert client.chat("gpt-test", "after the outage")[0] == 200
    otel_setup.stop()
    events = checks.calls(checks.load_events(gw.export()))
    # The call made once the gateway is back is recorded.
    assert any(e["kind"] == "llm.request" for e in events)


def test_chain_fails_closed(chain_setup: scenario.Setup) -> None:
    """With undenia-gateway in the path, its outage refuses calls: nothing bypasses it."""
    chain_setup.start()
    gw = chain_setup.gateway
    assert gw is not None and gw.proc is not None
    client = chain_setup.client()
    client.mcp_initialize("/mcp")
    harness.stop(gw.proc)
    gw.proc = None
    before_mcp = len(chain_setup.up.mcp_rec.requests)
    before_llm = len(chain_setup.up.openai_rec.requests)
    status, _ = client.chat("gpt-test", "while the gateway is down")
    assert status >= 500
    with pytest.raises(RuntimeError):
        client.call_tool("/mcp", "lookup_invoice", {"invoice_id": "x"})
    assert len(chain_setup.up.mcp_rec.requests) == before_mcp
    assert len(chain_setup.up.openai_rec.requests) == before_llm


@pytest.mark.parametrize("name", ["otel", "chain"])
def test_admin_config_dump_hides_tokens(
    agw_bin: str, bin_dir: Path, tmp_path: Path, name: str
) -> None:
    setup = scenario.Setup(name, f"bin:{agw_bin}", bin_dir, tmp_path)
    try:
        setup.start()
        assert setup.agw is not None
        url = f"http://127.0.0.1:{setup.agw.admin_port}/config_dump"
        with urllib.request.urlopen(url, timeout=10) as r:
            dump = r.read()
        assert len(dump) > 100
        found = checks.leaks(dump, {**setup.tokens, "provider": scenario.PROVIDER_KEY})
        assert found == []
    finally:
        setup.close()


# --- the receiver on captured requests (no agentgateway needed) ----------------------


@pytest.mark.parametrize("version", fixture_versions())
def test_receiver_maps_captured_requests(bin_dir: Path, tmp_path: Path, version: str) -> None:
    gw = harness.Gateway(bin_dir, tmp_path, harness.free_port(), harness.free_port(), "unused")
    gw.setup()
    gw.start()
    try:
        token = gw.token(scenario.OTEL_TOKEN_AGENT)
        for path in sorted(SPANS.glob(f"agentgateway-{version}-*.pb")):
            req = urllib.request.Request(
                f"{gw.url}/v1/otlp/traces",
                data=path.read_bytes(),
                headers={
                    "content-type": "application/x-protobuf",
                    "authorization": f"Bearer {token}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as r:
                assert r.status == 200
    finally:
        gw.stop()
    raw = gw.export()
    problems = checks.check_otel(
        checks.load_events(raw),
        agw_version=version,
        content=True,
        token_agent=scenario.OTEL_TOKEN_AGENT,
        declared_agent=scenario.DECLARED_AGENT,
        prompt=scenario.CLIENT_MARKS["prompt"],
        tool_args=scenario.TOOL_ARGS,
    )
    assert problems == []
    assert checks.leaks(raw, {**fakes.MARKS, **scenario.CLIENT_MARKS}) == []
    export = tmp_path / "export.jsonl"
    export.write_bytes(raw)
    rust_ok, py_ok, out = gw.verify(export)
    assert rust_ok and py_ok, out
