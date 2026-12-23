# SPDX-License-Identifier: Apache-2.0
"""The captured spans, and live Strands runs, through a real undenia-gateway.

Needs ``undenia-gateway`` and ``undenia-verify`` (``cargo build -p
undenia-gateway -p undenia-verify``; ``UNDENIA_BIN_DIR`` when they are not in
the repository's ``target/debug``). Skipped otherwise.
"""

from __future__ import annotations

import json
import os
import shutil
import string
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse
from strands import Agent, tool

import app
import fake_provider
import harness
from conftest import ROOT, Switch
from spans import CAPTURES, EMPTY, FIXTURES, load, resource
from test_fixtures import lang, tool_content_missing

pytestmark = pytest.mark.gateway

Replayed = tuple[Path, list[dict[str, Any]], tuple[bool, bool, str]]


@pytest.fixture(scope="module")
def replayed(bins: Path) -> Iterator[Replayed]:
    gw = harness.Gateway(bins)
    with gw:
        for i, capture in enumerate(CAPTURES):
            token = gw.token(f"app-{capture}")
            for path in sorted((FIXTURES / capture).glob("*.pb")):
                status, body = gw.send(token, path.read_bytes(), compress=i % 2 == 0)
                assert status == 200, (path, body)
                assert not ExportTraceServiceResponse.FromString(body).HasField("partial_success")
    export = gw.export()
    result = gw.verify(export)
    yield export, harness.events(export), result
    gw.cleanup()


def of(evts: list[dict[str, Any]], agent: str) -> list[dict[str, Any]]:
    return [e for e in harness.declared(evts) if e["agent"]["id"] == agent]


def test_export_verifies_with_both_verifiers(replayed: Replayed) -> None:
    _, _, (rust, py, output) = replayed
    assert rust, output
    assert py, output


def test_nothing_in_clear(replayed: Replayed) -> None:
    export, _, _ = replayed
    raw = export.read_bytes()
    for needle in ("MARK", "alice", "invoice 77", "password", "Traceback", "scrubbed-key"):
        assert needle.encode() not in raw, needle


@pytest.mark.parametrize("capture", CAPTURES)
def test_model_calls(replayed: Replayed, capture: str) -> None:
    _, evts, _ = replayed
    mine = of(evts, f"app-{capture}")
    spans = {s.span_id.hex(): s for s in load(capture)}
    service = resource(capture)["service.name"]
    requests = [e for e in mine if e["kind"] == "llm.request"]
    responses = [e for e in mine if e["kind"] == "llm.response"]
    assert len(requests) == len(responses) == 7
    for req, resp in zip(requests, responses, strict=True):
        span = spans[req["data"]["span_id"]]
        d, r = req["data"], resp["data"]
        assert r["span_id"] == d["span_id"]
        assert d["operation"] == "chat"
        assert d["convention"] == "gen_ai"
        assert d["via"]["name"] == service
        assert d["declared_agent_id"] == "invoice-agent-1"
        assert d["declared_agent_name"] == "invoice_agent"
        assert d["provider"] == ("strands-agents" if lang(capture) == "py" else service)
        assert d["model"] == span.attrs["gen_ai.request.model"]
        assert d["body_sha256"] == span.hash("request")
        assert r["body_sha256"] == span.hash("response")
        assert "body_missing" not in d
        assert "response_id" not in r
        if span.error:
            assert r["error"]
            assert r["body_missing"] is True
            assert r["body_sha256"] == EMPTY
        else:
            assert r["tokens_in"] == span.attrs["gen_ai.usage.input_tokens"]
            assert r["tokens_out"] == span.attrs["gen_ai.usage.output_tokens"]


@pytest.mark.parametrize("capture", CAPTURES)
def test_tool_calls(replayed: Replayed, capture: str) -> None:
    _, evts, _ = replayed
    mine = of(evts, f"app-{capture}")
    spans = {s.span_id.hex(): s for s in load(capture)}
    service = resource(capture)["service.name"]
    calls = [e["data"] for e in mine if e["kind"] == "mcp.call"]
    results = [e["data"] for e in mine if e["kind"] == "mcp.result"]
    assert [c["tool"] for c in calls] == ["lookup_invoice", "lookup_invoice", "charge_card"]
    assert len(results) == 3
    for call, result in zip(calls, results, strict=True):
        span = spans[call["span_id"]]
        assert call["call_id"] == result["call_id"] == "call_strands_1"
        assert call["server"] == f"{service}:local"
        assert call["declared_agent_id"] == "invoice-agent-1"
        assert call["args_sha256"] == span.hash("args")
        assert result["result_sha256"] == span.hash("result")
        assert ("args_missing" in call) == tool_content_missing(capture)
        assert ("result_missing" in result) == (span.content("result") is None)
        failed = call["tool"] == "charge_card"
        assert ("error" in result) == failed


# --- live runs -----------------------------------------------------------


def run_app(
    script: list[str], gw: harness.Gateway, token: str, provider: str, **extra: str
) -> subprocess.CompletedProcess[str]:
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "APP_"))},
        "OPENAI_BASE_URL": provider,
        "OPENAI_API_KEY": "fixture-key",
        "OTEL_SERVICE_NAME": extra.pop("service", "live-app"),
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"{gw.url}/v1/otlp/traces",
        "OTEL_EXPORTER_OTLP_TRACES_HEADERS": f"Authorization=Bearer%20{token}",
        **extra,
    }
    return subprocess.run(
        script, env=env, capture_output=True, text=True, timeout=180, check=False, cwd=ROOT
    )


@pytest.fixture(scope="module")
def live(bins: Path) -> Iterator[tuple[list[dict[str, Any]], tuple[bool, bool, str], bytes]]:
    """The Python and TypeScript apps through one gateway, documented setup and gap demos."""
    server = fake_provider.start(harness.free_port())
    provider = f"http://127.0.0.1:{server.server_address[1]}/v1"
    gw = harness.Gateway(bins)
    py = [sys.executable, str(ROOT / "e2e" / "app.py")]
    with gw:
        token = gw.token("live")
        for name, extra in {
            "documented": {},
            "latest": {"OTEL_SEMCONV_STABILITY_OPT_IN": "gen_ai_latest_experimental"},
            # A long run (slow tools, short batch delay) without trace_attributes:
            # the calls leave before the run span that names the agent.
            "unnamed": {
                "APP_AGENT_ID": "",
                "APP_TOOL_DELAY": "0.4",
                "OTEL_BSP_SCHEDULE_DELAY": "50",
            },
            "named": {"APP_TOOL_DELAY": "0.4", "OTEL_BSP_SCHEDULE_DELAY": "50"},
        }.items():
            out = run_app(py, gw, token, provider, service=f"py-{name}", **extra)
            assert out.returncode == 0, out.stdout + out.stderr
        ts = ROOT / "typescript"
        if shutil.which("node") and (ts / "node_modules").is_dir():
            out = run_app(
                ["node", str(ts / "app.ts")], gw, token, provider, service="ts-documented"
            )
            assert out.returncode == 0, out.stdout + out.stderr
    export = gw.export()
    result = gw.verify(export)
    yield harness.declared(harness.events(export)), result, export.read_bytes()
    gw.cleanup()
    server.shutdown()


def via(evts: list[dict[str, Any]], service: str) -> list[dict[str, Any]]:
    return [e for e in evts if e["data"]["via"]["name"] == service]


@pytest.mark.parametrize("service", ["py-documented", "py-latest", "ts-documented"])
def test_live_documented_setup(
    live: tuple[list[dict[str, Any]], tuple[bool, bool, str], bytes], service: str
) -> None:
    evts, (rust, py, output), raw = live
    assert rust, output
    assert py, output
    mine = via(evts, service)
    if service.startswith("ts") and not mine:
        pytest.skip("TypeScript app not installed (npm ci in typescript/)")
    kinds = [e["kind"] for e in mine]
    assert kinds.count("llm.request") == kinds.count("llm.response") == 7
    assert kinds.count("mcp.call") == kinds.count("mcp.result") == 3
    for e in mine:
        assert e["agent"]["id"] == "live"
        assert e["data"]["declared_agent_id"] == "invoice-agent-1"
        assert e["data"]["declared_agent_name"] == "invoice_agent"
    for mark in (*app.MARKS, fake_provider.ANSWER_TEXT, "CANARY", "fixture-key"):
        assert mark.encode() not in raw
        assert json.dumps(mark).encode() not in raw


def test_live_long_run_needs_trace_attributes(
    live: tuple[list[dict[str, Any]], tuple[bool, bool, str], bytes],
) -> None:
    evts, _, _ = live
    unnamed = [e for e in via(evts, "py-unnamed") if e["kind"] in ("mcp.call", "llm.request")]
    named = [e for e in via(evts, "py-named") if e["kind"] in ("mcp.call", "llm.request")]
    assert len(unnamed) == len(named) == 10
    # Without trace_attributes, calls exported in an earlier batch than their run
    # span fall back to service.name (the first model calls always do).
    assert "py-unnamed" in {e["data"]["declared_agent_id"] for e in unnamed}
    assert {e["data"]["declared_agent_id"] for e in named} == {"invoice-agent-1"}


# --- property: no content in clear ---------------------------------------

TEXT = st.text(
    alphabet=string.ascii_letters + string.digits + " _-éßж漢\"\\'", min_size=16, max_size=60
)
SEEN: list[str] = []


@pytest.fixture(scope="module")
def property_gateway(bins: Path) -> Iterator[tuple[harness.Gateway, str]]:
    gw = harness.Gateway(bins)
    with gw:
        yield gw, gw.token("prop")
    gw.cleanup()


@settings(
    max_examples=12,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(prompt=TEXT, system=TEXT, note=TEXT, result=TEXT, answer=TEXT)
def test_no_content_reaches_the_chain(
    property_gateway: tuple[harness.Gateway, str],
    provider_env: fake_provider.Server,
    switch: Switch,
    prompt: str,
    system: str,
    note: str,
    result: str,
    answer: str,
) -> None:
    gw, token = property_gateway
    provider_env.state.update(answer=answer, args={"customer": "c", "note": note})
    switch.target = OTLPSpanExporter(
        endpoint=f"{gw.url}/v1/otlp/traces", headers={"Authorization": f"Bearer {token}"}
    )

    @tool
    def lookup_invoice(customer: str, note: str) -> str:
        """Look up what a customer owes.

        Args:
            customer: the customer.
            note: a note.
        """
        return result

    agent = Agent(
        model=app.model(),
        name="prop_agent",
        system_prompt=system,
        tools=[lookup_invoice],
        callback_handler=None,
        trace_attributes={"gen_ai.agent.id": "prop-agent"},
    )
    assert answer in str(agent(prompt))
    SEEN.extend([prompt, system, note, result, answer])


def test_property_export_holds_no_content(
    property_gateway: tuple[harness.Gateway, str],
) -> None:
    gw, _ = property_gateway
    assert SEEN, "the property test must run first"
    export = gw.export()
    rust, py, output = gw.verify(export)
    assert rust, output
    assert py, output
    raw = export.read_bytes()
    evts = harness.declared(harness.events(export))
    assert len([e for e in evts if e["kind"] == "mcp.call"]) >= len(SEEN) // 5
    for text in SEEN:
        assert text.encode() not in raw
        assert json.dumps(text)[1:-1].encode() not in raw
