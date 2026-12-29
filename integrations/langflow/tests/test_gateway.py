# SPDX-License-Identifier: Apache-2.0
"""The captured spans through a real undenia-gateway (its OTLP receiver).

Needs ``undenia-gateway`` and ``undenia-verify`` (``cargo build -p
undenia-gateway -p undenia-verify``; ``UNDENIA_BIN_DIR`` when they are not in
the repository's ``target/debug``). Skipped otherwise. No Langflow needed.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse

import harness
from spans import CAPTURES, EMPTY, FIXTURES, load, resource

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
    for needle in ("MARK", "alice", "invoice 77", "model refused", "ledger", "Traceback", "*****"):
        assert needle.encode() not in raw, needle


@pytest.mark.parametrize("capture", CAPTURES)
def test_model_calls(replayed: Replayed, capture: str) -> None:
    _, evts, _ = replayed
    mine = of(evts, f"app-{capture}")
    spans = {s.span_id.hex(): s for s in load(capture)}
    service = resource(capture)["service.name"]
    requests = [e["data"] for e in mine if e["kind"] == "llm.request"]
    responses = [e["data"] for e in mine if e["kind"] == "llm.response"]
    # Nine LangChain model calls, plus the three Language Model component runs (gap 1).
    assert len(requests) == len(responses) == 12
    for d, r in zip(requests, responses, strict=True):
        span = spans[d["span_id"]]
        assert r["span_id"] == d["span_id"]
        assert d["convention"] == "openinference"
        assert d["operation"] == "chat"
        assert d["via"]["name"] == service
        assert d["declared_agent_id"] == service  # no agent in the spans (gap 2)
        assert d["body_sha256"] == span.hash("request")
        assert r["body_sha256"] == span.hash("response")
        if span.component:
            assert d["model"] == "unknown"
            continue
        assert d["provider"] == "openai"
        assert d["model"] == span.attrs["llm.model_name"]
        if span.error:
            assert r["error"] == span.exception_type
            assert "error_message_sha256" in r
        else:
            assert "error" not in r
            assert r["tokens_in"] == span.attrs["llm.token_count.prompt"]
            assert r["tokens_out"] == span.attrs["llm.token_count.completion"]
    assert sum(1 for d in requests if d["model"] == "unknown") == 3


@pytest.mark.parametrize("capture", CAPTURES)
def test_tool_calls(replayed: Replayed, capture: str) -> None:
    _, evts, _ = replayed
    mine = of(evts, f"app-{capture}")
    spans = {s.span_id.hex(): s for s in load(capture)}
    service = resource(capture)["service.name"]
    calls = [e["data"] for e in mine if e["kind"] == "mcp.call"]
    results = [e["data"] for e in mine if e["kind"] == "mcp.result"]
    assert [c["tool"] for c in calls][:2] == ["lookup_invoice", "evaluate_expression"]
    assert {c["tool"] for c in calls[2:]} == {"void_invoice"}
    assert len(results) == len(calls)
    for call, result in zip(calls, results, strict=True):
        span = spans[call["span_id"]]
        assert call["server"] == f"{service}:local"
        assert call["call_id"] == result["call_id"] == call["span_id"]
        assert call["args_sha256"] == span.hash("args")
        assert result["result_sha256"] == span.hash("result")
        if call["tool"] == "void_invoice":
            assert result["error"] == "ValueError"
            assert result["result_missing"] is True
            assert result["result_sha256"] == EMPTY
        else:
            assert "error" not in result


@pytest.mark.parametrize("capture", CAPTURES)
def test_context_spans_make_no_event(replayed: Replayed, capture: str) -> None:
    _, evts, _ = replayed
    mine = {e["data"]["span_id"] for e in of(evts, f"app-{capture}")}
    for s in load(capture):
        if s.kind not in ("LLM", "TOOL"):
            assert s.span_id.hex() not in mine, s.name
