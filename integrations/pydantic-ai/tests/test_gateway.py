# SPDX-License-Identifier: Apache-2.0
"""The captured spans, and live Pydantic AI runs, through a real undenia-gateway.

Needs ``undenia-gateway`` and ``undenia-verify`` (``cargo build -p
undenia-gateway -p undenia-verify``; ``UNDENIA_BIN_DIR`` when they are not in
the repository's ``target/debug``). Skipped otherwise.
"""

from __future__ import annotations

import importlib.metadata
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import app
import harness
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from undenia.client import content_sha256

from spans import FIXTURES, VERSIONS, SpanData, load, vtuple
from undenia_pydantic_ai import instrument

pytestmark = pytest.mark.gateway

REQUEST_CONTENT = ("gen_ai.input.messages", "gen_ai.system_instructions", "gen_ai.tool.definitions")
RESPONSE_CONTENT = ("gen_ai.output.messages",)
EMPTY = content_sha256(b"")


def documented_hash(span: SpanData, keys: tuple[str, ...]) -> str:
    """The receiver's documented hash of the content attributes of a span."""
    attrs = {k: span.attrs[k] for k in keys if k in span.attrs}
    return content_sha256({"attributes": attrs, "events": []}) if attrs else EMPTY


@pytest.fixture(scope="module")
def replayed(bins: Path) -> Iterator[tuple[Path, list[dict[str, Any]], tuple[bool, bool, str]]]:
    gw = harness.Gateway(bins)
    with gw:
        for i, version in enumerate(VERSIONS):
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


def test_export_verifies_with_both_verifiers(
    replayed: tuple[Path, list[dict[str, Any]], tuple[bool, bool, str]],
) -> None:
    _, _, (rust, py, output) = replayed
    assert rust, output
    assert py, output


def test_nothing_in_clear(
    replayed: tuple[Path, list[dict[str, Any]], tuple[bool, bool, str]],
) -> None:
    export, _, _ = replayed
    raw = export.read_bytes()
    for needle in ("MARK", "alice", "fixture-key", "Traceback", "invoice 77", "password"):
        assert needle.encode() not in raw, needle


@pytest.mark.parametrize("version", VERSIONS)
def test_model_calls(
    replayed: tuple[Path, list[dict[str, Any]], tuple[bool, bool, str]], version: str
) -> None:
    _, evts, _ = replayed
    mine = of(evts, version)
    spans = {s.span_id.hex(): s for s in load(version)}
    requests = [e for e in mine if e["kind"] == "llm.request"]
    responses = [e for e in mine if e["kind"] == "llm.response"]
    # Six calls, plus (2.x) the fallback's failed attempt, recorded on its own.
    attempts = sum("pydantic_ai.model_request.attempt" in s.attrs for s in spans.values())
    assert attempts == (1 if vtuple(version) >= (2,) else 0)
    assert len(requests) == len(responses) == 6 + attempts
    for req, resp in zip(requests, responses, strict=True):
        span = spans[req["data"]["span_id"]]
        assert resp["data"]["span_id"] == req["data"]["span_id"]
        assert req["data"]["provider"] == "openai"
        assert req["data"]["operation"] == "chat"
        assert req["data"]["convention"] == "gen_ai"
        assert req["data"]["via"]["name"] == "fixture-app"
        assert req["data"]["otel_scope"]["name"] == "pydantic-ai"
        assert req["data"]["body_sha256"] == documented_hash(span, REQUEST_CONTENT)
        assert resp["data"]["body_sha256"] == documented_hash(span, RESPONSE_CONTENT)
        if span.error:
            assert resp["data"]["error"]
            assert req["data"]["body_missing"] is True
        else:
            assert resp["data"]["tokens_in"] == span.attrs["gen_ai.usage.input_tokens"]
            assert resp["data"]["tokens_out"] == span.attrs["gen_ai.usage.output_tokens"]
            assert "body_missing" not in req["data"]
            if vtuple(version) >= (1, 78):
                assert resp["data"]["response_id"] == span.attrs["gen_ai.response.id"]
                assert resp["data"]["finish_reasons"]
                assert resp["data"]["conversation_id"] == span.attrs["gen_ai.conversation.id"]


@pytest.mark.parametrize("version", VERSIONS)
def test_tool_calls(
    replayed: tuple[Path, list[dict[str, Any]], tuple[bool, bool, str]], version: str
) -> None:
    _, evts, _ = replayed
    mine = of(evts, version)
    spans = {s.span_id.hex(): s for s in load(version)}
    args_key, result_key = (
        ("gen_ai.tool.call.arguments", "gen_ai.tool.call.result")
        if vtuple(version) >= (2,)
        else ("tool_arguments", "tool_response")
    )
    calls = {e["data"]["tool"]: e["data"] for e in mine if e["kind"] == "mcp.call"}
    results = {e["data"]["tool"]: e["data"] for e in mine if e["kind"] == "mcp.result"}
    assert set(calls) == set(results) == {"lookup_invoice", "charge_card"}
    for tool, call in calls.items():
        span = spans[call["span_id"]]
        assert call["call_id"] == "call_pyd_1"
        assert call["server"] == "fixture-app:local"
        assert call["args_sha256"] == documented_hash(span, (args_key,))
        assert "args_missing" not in call
        assert results[tool]["args_sha256"] == call["args_sha256"]
    ok = results["lookup_invoice"]
    assert ok["result_sha256"] == documented_hash(spans[ok["span_id"]], (result_key,))
    failed = results["charge_card"]
    assert failed["error"] == "RuntimeError"
    assert failed["result_missing"] is True


@pytest.mark.parametrize("version", VERSIONS)
def test_agent_identity(
    replayed: tuple[Path, list[dict[str, Any]], tuple[bool, bool, str]], version: str
) -> None:
    _, evts, _ = replayed
    mine = of(evts, version)
    assert all(e["agent"]["id"] == f"app-{version}" for e in mine)
    attempts = {
        s.span_id.hex() for s in load(version) if "pydantic_ai.model_request.attempt" in s.attrs
    }
    named = [e for e in mine if e["data"]["span_id"] not in attempts]
    if vtuple(version) < (1, 1):
        # Gap: only `agent_name` on the run span; the helper fixes it.
        assert {e["data"]["declared_agent_id"] for e in mine} == {"fixture-app"}
    else:
        assert {e["data"]["declared_agent_id"] for e in named} == {app.AGENT_NAME}


@pytest.mark.parametrize("version", VERSIONS)
def test_fallback_answer_is_recorded(
    replayed: tuple[Path, list[dict[str, Any]], tuple[bool, bool, str]], version: str
) -> None:
    _, evts, _ = replayed
    responses = [e["data"] for e in of(evts, version) if e["kind"] == "llm.response"]
    backup = [d for d in responses if d["model"] == "gpt-backup"]
    # The call that answered is recorded with its content hashes...
    assert len(backup) == 1
    assert "error" not in backup[0]
    assert backup[0]["body_sha256"] != EMPTY
    # ...and, in 2.x, the fallback's failed attempt too (it was billed), as
    # a failed call of its own that does not hide its parent.
    failed = [d for d in responses if d["model"] == "always-fails"]
    assert len(failed) == (2 if vtuple(version) >= (2,) else 1)
    assert all(d["error"] for d in failed)


def pyd_version() -> tuple[int, ...]:
    return tuple(int(x) for x in importlib.metadata.version("pydantic-ai-slim").split(".")[:2])


def test_helper_names_the_agent_in_long_runs(
    bins: Path, provider_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Calls exported before their run span (short batch delay, slow tool) keep the agent."""
    from test_integration import model

    monkeypatch.setenv("OTEL_BSP_SCHEDULE_DELAY", "20")
    gw = harness.Gateway(bins)
    with gw:
        token = gw.token("live")
        inst = instrument(gw.url, token, service_name="live-app", timeout=2)
        try:
            agent = Agent(model(provider_url), name=app.AGENT_NAME)

            @agent.tool_plain
            def lookup_invoice(customer: str, note: str) -> str:
                time.sleep(0.3)
                return app.TOOL_RESULT

            agent.run_sync(app.PROMPT_TEXT)
            assert inst.force_flush(5000)
        finally:
            inst.shutdown()
            Agent.instrument_all(False)
        assert inst.stats().failed_spans == 0
    export = gw.export()
    rust, py, output = gw.verify(export)
    assert rust and py, output
    mine = harness.declared(harness.events(export), "live-app")
    kinds = sorted(e["kind"] for e in mine)
    assert kinds == sorted(["llm.request", "llm.response"] * 2 + ["mcp.call", "mcp.result"])
    assert {e["data"]["declared_agent_id"] for e in mine} == {app.AGENT_NAME}
    gw.cleanup()


text = st.text(st.characters(exclude_categories=["Cs"]), min_size=1, max_size=40)


@settings(
    max_examples=3,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(st.lists(st.tuples(text, text, text, text), min_size=4, max_size=4))
def test_no_content_reaches_the_chain(bins: Path, contents: list[tuple[str, ...]]) -> None:
    """Prompts, tool arguments, tool results and answers never appear in clear."""
    marked = [
        tuple(f"LEAK{i}{j}-{v}" for j, v in enumerate(group)) for i, group in enumerate(contents)
    ]
    gw = harness.Gateway(bins)
    with gw:
        token = gw.token("prop")
        inst = instrument(gw.url, token, service_name="prop-app", timeout=2)
        try:
            for prompt, args, result, answer in marked:

                def respond(
                    messages: list[ModelMessage], info: AgentInfo, a: str = args, t: str = answer
                ) -> ModelResponse:
                    done = any(
                        getattr(p, "part_kind", "") == "tool-return"
                        for m in messages
                        for p in getattr(m, "parts", [])
                    )
                    if done:
                        return ModelResponse(parts=[TextPart(t)])
                    return ModelResponse(parts=[ToolCallPart("lookup", {"query": a})])

                agent = Agent(FunctionModel(respond), name="prop_agent", instructions=prompt)

                @agent.tool_plain
                def lookup(query: str, r: str = result) -> str:
                    return r

                assert agent.run_sync(prompt).output == answer
            assert inst.force_flush(5000)
        finally:
            inst.shutdown()
            Agent.instrument_all(False)
    export = gw.export()
    raw = export.read_bytes()
    mine = harness.declared(harness.events(export), "prop-app")
    assert sum(e["kind"] == "mcp.call" for e in mine) == len(marked)
    for group in marked:
        for value in group:
            assert value.encode() not in raw
            assert json.dumps(value)[1:-1].encode() not in raw
    gw.cleanup()
