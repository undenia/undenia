# SPDX-License-Identifier: Apache-2.0
"""smolagents's spans through a real undenia-gateway, verified.

Needs the ``undenia-gateway`` and ``undenia-verify`` binaries (``cargo build
-p undenia-gateway -p undenia-verify``, or ``UNDENIA_BIN_DIR``); skipped
without them. The captured fixtures are replayed and every hash recomputed;
the app runs live; a property test runs it on generated content and looks for
it in the export. Both verifiers must say ``intact``.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

import app
import fake_provider
import harness
import spans
from conftest import SERVICE, Switch
from spans import SpanData
from test_fixtures import TOOLS

pytestmark = pytest.mark.gateway
HASHES = {
    "llm.request": ("body_sha256", "request"),
    "llm.response": ("body_sha256", "response"),
    "mcp.call": ("args_sha256", "args"),
    "mcp.result": ("result_sha256", "result"),
}


@pytest.fixture
def gateway(bins: Path) -> Iterator[harness.Gateway]:
    gw = harness.Gateway(bins)
    with gw:
        yield gw
    gw.cleanup()


def verified(gw: harness.Gateway) -> tuple[list[dict[str, Any]], bytes]:
    export = gw.export()
    rust, py, output = gw.verify(export)
    assert rust, output
    assert py, output
    return harness.events(export), export.read_bytes()


def by_agent(evts: list[dict[str, Any]], agent: str) -> list[dict[str, Any]]:
    return [e for e in evts if e["agent"]["id"] == agent and e["data"].get("source") == "declared"]


def check_events(mine: list[dict[str, Any]], source: dict[str, SpanData], service: str) -> None:
    kinds = Counter(e["kind"] for e in mine)
    tools = len(TOOLS)
    assert kinds == {"llm.request": 7, "llm.response": 7, "mcp.call": tools, "mcp.result": tools}
    for e in mine:
        d = e["data"]
        assert d["convention"] == "openinference"
        assert d["via"]["name"] == service
        span = source[d["span_id"]]
        key, part = HASHES[e["kind"]]
        assert d[key] == span.hash(part), (e["kind"], d)
        assert "error_message" not in d
        if e["kind"] in {"llm.response", "mcp.result"}:
            assert ("error" in d) == span.error
        if e["kind"].startswith("mcp."):
            assert d["server"] == f"{service}:local"
    models = Counter(e["data"]["model"] for e in mine if e["kind"] == "llm.response")
    assert models == {"gpt-e2e": 6, "unknown": 1}
    results = [e["data"] for e in mine if e["kind"] == "mcp.result"]
    assert sorted(r["tool"] for r in results) == TOOLS
    assert [r["tool"] for r in results if r.get("error")] == ["charge_card"]


def test_captured_fixtures_become_verified_evidence(gateway: harness.Gateway) -> None:
    for capture in spans.CAPTURES:
        token = gateway.token(capture)
        for path in sorted((spans.FIXTURES / capture).glob("*.pb")):
            status, _ = gateway.send(token, path.read_bytes())
            assert status == 200, path
    evts, raw = verified(gateway)
    assert b"MARK" not in raw
    for capture in spans.CAPTURES:
        source = {s.span_id.hex(): s for s in spans.load(capture)}
        check_events(by_agent(evts, capture), source, spans.service(capture))


def test_the_app_through_the_gateway(
    gateway: harness.Gateway, provider_env: fake_provider.Server, switch: Switch
) -> None:
    token = gateway.token("invoice-app")
    switch.target = OTLPSpanExporter(
        endpoint=f"{gateway.url}/v1/otlp/traces",
        headers={"Authorization": f"Bearer {token}"},
        timeout=5,
    )
    switch.tee = True
    assert app.run_cases() == [fake_provider.ANSWER_TEXT] * 3
    live = {s.span_id.hex(): s for s in spans.from_sdk(switch.memory.get_finished_spans())}
    evts, raw = verified(gateway)
    for mark in (*app.MARKS, fake_provider.ANSWER_TEXT, token):
        assert mark.encode() not in raw
        assert json.dumps(mark).encode() not in raw
    check_events(by_agent(evts, "invoice-app"), live, SERVICE)


# The spaces keep a generated value from ever matching a hash or an id.
TEXT = (
    st.text(
        alphabet=st.characters(codec="utf-8", exclude_categories=("Cs", "Cc")),
        min_size=4,
        max_size=40,
    )
    .filter(lambda s: len(s.strip()) >= 4)
    .map(lambda s: f"secret {s.strip()} end")
)


def test_no_content_ever_reaches_the_chain(
    gateway: harness.Gateway, provider_env: fake_provider.Server, switch: Switch
) -> None:
    token = gateway.token("property")
    switch.target = OTLPSpanExporter(
        endpoint=f"{gateway.url}/v1/otlp/traces",
        headers={"Authorization": f"Bearer {token}"},
        timeout=5,
    )
    secrets: list[str] = []

    @settings(
        max_examples=12,
        deadline=None,
        suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
    )
    @given(prompt=TEXT, system=TEXT, answer=TEXT, note=TEXT, result=TEXT)
    def one(prompt: str, system: str, answer: str, note: str, result: str) -> None:
        provider_env.state.update(answer=answer, args={"customer": "alice", "note": note})
        original = (app.SYSTEM, app.TOOL_RESULT)
        app.SYSTEM, app.TOOL_RESULT = system, result
        try:
            assert app.turn(prompt).strip() == answer.strip()
        finally:
            app.SYSTEM, app.TOOL_RESULT = original
        secrets.extend([prompt, system, answer, note, result])

    one()
    evts, raw = verified(gateway)
    assert len(by_agent(evts, "property")) >= 12 * 6
    for value in secrets:
        assert value.encode() not in raw, value
        assert json.dumps(value).encode() not in raw, value
        assert json.dumps(value, ensure_ascii=False).encode() not in raw, value
