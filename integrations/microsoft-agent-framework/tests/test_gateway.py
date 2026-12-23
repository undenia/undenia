# SPDX-License-Identifier: Apache-2.0
"""The captured spans, and live Agent Framework runs, through a real undenia-gateway.

Needs ``undenia-gateway`` and ``undenia-verify`` (``cargo build -p
undenia-gateway -p undenia-verify``; ``UNDENIA_BIN_DIR`` when they are not in
the repository's ``target/debug``). Skipped otherwise.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import app
import fake_provider
import harness
import pytest
from agent_framework import Agent, tool
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from undenia.client import content_sha256

from conftest import reset_global_tracer_provider
from spans import ALL, BASELINE, FIXTURES, VERSIONS, SpanData, load, vtuple
from undenia_agent_framework import instrument

pytestmark = pytest.mark.gateway

REQUEST_CONTENT = ("gen_ai.input.messages", "gen_ai.system_instructions", "gen_ai.tool.definitions")
RESPONSE_CONTENT = ("gen_ai.output.messages",)
EMPTY = content_sha256(b"")
Replayed = tuple[Path, list[dict[str, Any]], tuple[bool, bool, str]]


def documented_hash(span: SpanData, keys: tuple[str, ...]) -> str:
    """The receiver's documented hash of the content attributes of a span."""
    attrs = {k: span.attrs[k] for k in keys if k in span.attrs}
    return content_sha256({"attributes": attrs, "events": []}) if attrs else EMPTY


@pytest.fixture(scope="module")
def replayed(bins: Path) -> Iterator[Replayed]:
    gw = harness.Gateway(bins)
    with gw:
        for i, version in enumerate(ALL):
            token = gw.token(f"app-{version}")
            for path in sorted((FIXTURES / version).glob("*.pb")):
                status, body = gw.send(token, path.read_bytes(), compress=i % 2 == 0)
                assert status == 200, (path, body)
                assert not ExportTraceServiceResponse.FromString(body).HasField("partial_success")
    export = gw.export()
    result = gw.verify(export)
    evts = harness.events(export)
    yield export, evts, result
    gw.cleanup()


def of(evts: list[dict[str, Any]], version: str) -> list[dict[str, Any]]:
    return [e for e in harness.declared(evts) if e["agent"]["id"] == f"app-{version}"]


def test_export_verifies_with_both_verifiers(replayed: Replayed) -> None:
    _, _, (rust, py, output) = replayed
    assert rust, output
    assert py, output


def test_nothing_in_clear(replayed: Replayed) -> None:
    export, _, _ = replayed
    raw = export.read_bytes()
    for needle in ("MARK", "alice", "fixture-key", "STACK", "invoice 77", "password", "tersely"):
        assert needle.encode() not in raw, needle


@pytest.mark.parametrize("version", VERSIONS)
def test_model_calls(replayed: Replayed, version: str) -> None:
    _, evts, _ = replayed
    mine = of(evts, version)
    spans = {s.span_id.hex(): s for s in load(version)}
    requests = [e for e in mine if e["kind"] == "llm.request"]
    responses = [e for e in mine if e["kind"] == "llm.response"]
    assert len(requests) == len(responses) == 9
    for req, resp in zip(requests, responses, strict=True):
        span = spans[req["data"]["span_id"]]
        assert resp["data"]["span_id"] == req["data"]["span_id"]
        assert req["data"]["provider"] == "openai"
        assert req["data"]["operation"] == "chat"
        assert req["data"]["convention"] == "gen_ai"
        assert req["data"]["via"]["name"] == "fixture-app"
        assert req["data"]["otel_scope"]["name"] == "agent_framework"
        assert req["data"]["body_sha256"] == documented_hash(span, REQUEST_CONTENT)
        assert resp["data"]["body_sha256"] == documented_hash(span, RESPONSE_CONTENT)
        # Agent Framework sends the request content even when the call fails.
        assert "body_missing" not in req["data"]
        if span.error:
            assert resp["data"]["error"] == "ChatClientException"
            assert resp["data"]["body_missing"] is True
        else:
            assert "body_missing" not in resp["data"]
            assert resp["data"]["tokens_in"] == span.attrs["gen_ai.usage.input_tokens"]
            assert resp["data"]["tokens_out"] == span.attrs["gen_ai.usage.output_tokens"]
            assert resp["data"]["response_id"] == span.attrs["gen_ai.response.id"]
            if vtuple(version) >= (1, 29):
                assert resp["data"]["finish_reasons"]


@pytest.mark.parametrize("version", VERSIONS)
def test_tool_calls(replayed: Replayed, version: str) -> None:
    _, evts, _ = replayed
    mine = of(evts, version)
    spans = {s.span_id.hex(): s for s in load(version)}
    calls = [e["data"] for e in mine if e["kind"] == "mcp.call"]
    results = {e["data"]["span_id"]: e["data"] for e in mine if e["kind"] == "mcp.result"}
    assert len(calls) == len(results) == 4
    for call in calls:
        span = spans[call["span_id"]]
        assert call["call_id"] == span.attrs["gen_ai.tool.call.id"]
        assert call["call_id"].startswith("call_maf_")
        assert call["server"] == "fixture-app:local"
        assert call["args_sha256"] == documented_hash(span, ("gen_ai.tool.call.arguments",))
        assert "args_missing" not in call
        result = results[call["span_id"]]
        assert result["args_sha256"] == call["args_sha256"]
        if call["tool"] == "charge_card":
            assert result["error"] == "RuntimeError"
            assert result["result_missing"] is True
        else:
            assert result["result_sha256"] == documented_hash(span, ("gen_ai.tool.call.result",))
            assert "error" not in result


@pytest.mark.parametrize("version", ALL)
def test_agent_identity(replayed: Replayed, version: str) -> None:
    _, evts, _ = replayed
    mine = of(evts, version)
    spans = {s.span_id.hex(): s for s in load(version)}
    assert all(e["agent"]["id"] == f"app-{version}" for e in mine)
    for e in mine:
        span = spans[e["data"]["span_id"]]
        if span.file == "01-stream.pb" and vtuple(version) < (1, 2, 2):
            # Gap: streamed runs of Agent Framework < 1.2.2 have unparented
            # spans: the claimed agent falls back to service.name.
            assert e["data"]["declared_agent_id"] == "fixture-app"
            continue
        assert e["data"]["declared_agent_id"] == app.AGENT_ID
        assert e["data"]["declared_agent_name"] == app.AGENT_NAME


@pytest.mark.parametrize("version", BASELINE)
def test_baseline_conventions_record_calls_without_hashes(replayed: Replayed, version: str) -> None:
    """Why the setup keeps the latest conventions: the baseline loses every hash."""
    _, evts, _ = replayed
    mine = of(evts, version)
    assert sum(e["kind"] == "llm.request" for e in mine) == 9
    assert sum(e["kind"] == "mcp.call" for e in mine) == 4
    for e in mine:
        d = e["data"]
        if e["kind"].startswith("llm."):
            assert d["body_missing"] is True
            assert d["provider"] == "openai"
        else:
            assert d["args_missing"] is True
            assert d["call_id"].startswith("call_maf_")
        if e["kind"] == "mcp.result":
            assert d["result_missing"] is True


def run_live(cases: tuple[str, ...]) -> None:
    async def go() -> None:
        for case in cases:
            assert await app.run_case(case), case

    asyncio.run(go())


@pytest.mark.parametrize("helper", [True, False])
def test_long_runs_keep_their_agent_only_with_the_helper(
    bins: Path, provider_url: str, helper: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Calls exported before their agent span (short batch delay, slow tool)."""
    monkeypatch.setenv("OPENAI_BASE_URL", provider_url)
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    monkeypatch.setenv("APP_TOOL_DELAY", "0.4")
    gw = harness.Gateway(bins)
    with gw:
        token = gw.token("live")
        if helper:
            monkeypatch.setenv("OTEL_BSP_SCHEDULE_DELAY", "20")
            inst = instrument(gw.url, token, service_name="live-app", timeout=2)
            run_live(("tool",))
            assert inst.force_flush(5000)
            assert inst.stats().failed_spans == 0
        else:
            from agent_framework.observability import enable_instrumentation

            provider = TracerProvider(
                resource=Resource.create({"service.name": "live-app"}), shutdown_on_exit=False
            )
            exporter = OTLPSpanExporter(
                endpoint=f"{gw.url}/v1/otlp/traces",
                headers={"authorization": f"Bearer {token}"},
                timeout=2,
            )
            provider.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=20))
            trace.set_tracer_provider(provider)
            enable_instrumentation(enable_sensitive_data=True)
            run_live(("tool",))
            assert provider.force_flush(5000)
        trace.get_tracer_provider().shutdown()  # type: ignore[attr-defined]
        reset_global_tracer_provider()
    export = gw.export()
    rust, py, output = gw.verify(export)
    assert rust and py, output
    mine = harness.declared(harness.events(export), "live-app")
    kinds = sorted(e["kind"] for e in mine)
    assert kinds == sorted(["llm.request", "llm.response"] * 2 + ["mcp.call", "mcp.result"])
    agents = {e["data"]["declared_agent_id"] for e in mine}
    if helper:
        assert agents == {app.AGENT_ID}
    else:
        # The gap the helper closes: the calls left before the agent span.
        assert "live-app" in agents
    gw.cleanup()


text = st.text(st.characters(exclude_categories=["Cs"]), min_size=1, max_size=40)


@settings(
    max_examples=3,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(st.lists(st.tuples(text, text, text, text, text), min_size=3, max_size=3))
def test_no_content_reaches_the_chain(bins: Path, contents: list[tuple[str, ...]]) -> None:
    """Prompts, instructions, tool arguments, tool results and answers never appear in clear."""
    marked = [
        tuple(f"LEAK{i}{j}-{v}" for j, v in enumerate(group)) for i, group in enumerate(contents)
    ]
    port = harness.free_port()
    provider = fake_provider.start(port)
    gw = harness.Gateway(bins)
    try:
        with gw:
            token = gw.token("prop")
            inst = instrument(gw.url, token, service_name="prop-app", timeout=2)

            async def go() -> None:
                for prompt, instructions, args, result, answer in marked:
                    provider.set_content(answer, {"query": args})

                    @tool
                    def lookup(query: str, r: str = result) -> str:
                        """Look something up."""
                        return r

                    agent = Agent(
                        client=_client(port),
                        name="prop_agent",
                        instructions=instructions,
                        tools=[lookup],
                    )
                    out = await agent.run(prompt)
                    assert out.text == answer

            asyncio.run(go())
            assert inst.force_flush(5000)
            inst.shutdown()
            reset_global_tracer_provider()
        export = gw.export()
        raw = export.read_bytes()
        mine = harness.declared(harness.events(export), "prop-app")
        assert sum(e["kind"] == "mcp.call" for e in mine) == len(marked)
        assert all("args_missing" not in e["data"] for e in mine if e["kind"] == "mcp.call")
        for group in marked:
            for value in group:
                assert value.encode() not in raw
                assert json.dumps(value)[1:-1].encode() not in raw
    finally:
        provider.shutdown()
        gw.cleanup()


def _client(port: int) -> Any:
    from agent_framework.openai import OpenAIChatClient

    return OpenAIChatClient(
        model="gpt-e2e", api_key="unused", base_url=f"http://127.0.0.1:{port}/v1"
    )
