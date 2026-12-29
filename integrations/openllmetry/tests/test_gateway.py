# SPDX-License-Identifier: Apache-2.0
"""OpenLLMetry's spans through a real undenia-gateway, verified.

Needs the ``undenia-gateway`` and ``undenia-verify`` binaries (``cargo build
-p undenia-gateway -p undenia-verify``, or ``UNDENIA_BIN_DIR``); skipped
without them.

* The captured fixtures of every instrumentation are replayed (one token per
  capture): the events, their attribution and claimed agent, and every hash,
  recomputed from the fixture's own attributes in the documented form.
* The app runs live with the documented setup, its spans exported to the
  gateway's receiver.
* A property test runs the app on generated prompts, answers, tool arguments
  and results: none appears in the export, raw or JSON-escaped.

Both verifiers must say ``intact``.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import openai
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

import app
import fake_provider
import harness
import spans
from conftest import SERVICE, Switch
from test_fixtures import EXPECT

pytestmark = pytest.mark.gateway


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


def test_captured_fixtures_become_verified_evidence(gateway: harness.Gateway) -> None:
    for capture in spans.CAPTURES:
        token = gateway.token(capture)
        for path in sorted((spans.FIXTURES / capture).glob("*.pb")):
            status, _ = gateway.send(token, path.read_bytes())
            assert status == 200, path
    evts, raw = verified(gateway)
    for mark in (b"MARK", b"scrubbed-key", b"customer owe", b"be terse", b"invoice total"):
        assert mark not in raw, mark

    for capture in spans.CAPTURES:
        exp = EXPECT[capture]
        mine = by_agent(evts, capture)
        kinds = Counter(e["kind"] for e in mine)
        assert kinds == {
            "llm.request": exp.model_calls,
            "llm.response": exp.model_calls,
            "mcp.call": exp.mapped_tools,
            "mcp.result": exp.mapped_tools,
        }, capture
        source = {s.span_id.hex(): s for s in spans.load(capture)}
        service = spans.resource(capture)["service.name"]
        for e in mine:
            d = e["data"]
            assert d["via"]["name"] == service
            assert d["convention"] == "gen_ai"
            span = source[d["span_id"]]
            if e["kind"] == "llm.request":
                assert d["body_sha256"] == span.hash("request"), capture
                assert d["provider"] == exp.provider
            elif e["kind"] == "llm.response":
                assert d["body_sha256"] == span.hash("response"), capture
                assert ("body_missing" in d) == span.error
                assert ("error" in d) == span.error
                assert "error_message" not in d
            elif e["kind"] == "mcp.call":
                assert d["tool"] == "lookup_invoice"
                bare = capture == "openllmetry-mcp2"
                assert d["server"] == ("mcp" if bare else f"{service}:local")
                # Only LangChain knows the model's tool call id: else the span id.
                if capture == "openllmetry-langchain":
                    assert d["call_id"].startswith("call_fake_")
                else:
                    assert d["call_id"] == d["span_id"]
                assert d["args_sha256"] == span.hash("args")
                assert ("args_missing" in d) == (span.content("args") is None)
            else:
                assert d["result_sha256"] == span.hash("result")
                assert ("error" in d) == span.error
        # The claimed agent.
        claimed = Counter(e["data"].get("declared_agent_id") for e in mine)
        if capture == "openllmetry-langchain":
            # Known by its name; the failed bare model call has no agent.
            assert claimed == {service: 2, "invoice_agent": len(mine) - 2}
            names = {e["data"].get("declared_agent_name") for e in mine}
            assert names == {"invoice_agent", None}
        else:
            assert claimed == {"invoice_agent": len(mine)}
            assert {e["data"]["declared_agent_name"] for e in mine} == {"invoice_agent"}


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
    assert app.run_cases(openai.OpenAI(max_retries=0)) == [fake_provider.ANSWER_TEXT] * 3
    live = {s.span_id.hex(): s for s in spans.from_sdk(switch.memory.get_finished_spans())}
    evts, raw = verified(gateway)
    for mark in app.MARKS:
        assert mark.encode() not in raw
        assert json.dumps(mark).encode() not in raw
    assert fake_provider.ANSWER_TEXT.encode() not in raw
    assert token.encode() not in raw
    mine = by_agent(evts, "invoice-app")
    kinds = Counter(e["kind"] for e in mine)
    assert kinds == {"llm.request": 7, "llm.response": 7, "mcp.call": 3, "mcp.result": 3}
    for e in mine:
        d = e["data"]
        assert d["via"]["name"] == SERVICE
        assert d["declared_agent_id"] == "invoice_agent"
        span = live[d["span_id"]]
        part = {
            "llm.request": "request",
            "llm.response": "response",
            "mcp.call": "args",
            "mcp.result": "result",
        }[e["kind"]]
        key = "body_sha256" if e["kind"].startswith("llm.") else f"{part}_sha256"
        assert d[key] == span.hash(part), (e["kind"], d)
    results = [e["data"] for e in mine if e["kind"] == "mcp.result"]
    assert [r["tool"] for r in results if r.get("error")] == ["charge_card"]
    responses = [e["data"] for e in mine if e["kind"] == "llm.response"]
    assert sum(r["tokens_out"] for r in responses) == 6 + 3 + 6 + 5 + 6 + 3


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
            assert app.turn(openai.OpenAI(max_retries=0), prompt) == answer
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
