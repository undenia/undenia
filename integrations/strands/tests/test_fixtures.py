# SPDX-License-Identifier: Apache-2.0
"""Mapping checks on the captured spans: every field the receiver reads.

The fixtures (``tests/fixtures/<py|ts>-<release>-<mode>/``) were captured from
real Strands Agents runs (``fixtures/capture.py``) with the documented setup:
``trace_attributes`` naming the agent. Each run has four cases: a tool call
(two model calls, one tool call), the same streamed, a failed model call and
a failed tool call. The receiver's GenAI table is
``gateway/src/otlp/tables.rs``.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from spans import CAPTURES, FIXTURES, SpanData, load, resource, versions

sys.path.append(str(Path(__file__).resolve().parents[3] / "gateway" / "tests" / "otlp" / "capture"))
import scrub

CALL_ID = "call_strands_1"


def lang(capture: str) -> str:
    return capture.split("-", maxsplit=1)[0]


def mode(capture: str) -> str:
    return capture.rsplit("-", 1)[1]


def release(capture: str) -> tuple[int, ...]:
    return tuple(int(x) for x in capture.split("-")[1].split("."))


# Differences between captures, in terms of the receiver's tables (design 0022).
def tool_content_as_messages(capture: str) -> bool:
    """Latest conventions before 1.51 (Python): tool input and output only in
    ``gen_ai.client.inference.operation.details`` events, as messages, which the
    receiver hashes as the call's arguments and result (fallback, #150)."""
    return lang(capture) == "py" and mode(capture) == "latest" and release(capture) < (1, 51)


def failed_tool_has_result(capture: str) -> bool:
    """Latest conventions leave ``gen_ai.tool.call.result`` out of a failed tool
    call; the messages of the fallback still hold its output."""
    return mode(capture) == "default" or tool_content_as_messages(capture)


def calls(capture: str) -> tuple[list[SpanData], list[SpanData]]:
    spans = load(capture)
    return (
        [s for s in spans if s.operation == "chat"],
        [s for s in spans if s.operation == "execute_tool"],
    )


def test_captures_present() -> None:
    langs = {lang(c) for c in CAPTURES}
    modes = {mode(c) for c in CAPTURES}
    assert langs == {"py", "ts"}
    assert modes == {"default", "latest"}
    # Lowest supported and locked/latest release of each SDK, both modes.
    assert len(CAPTURES) == 8


@pytest.mark.parametrize("capture", CAPTURES)
def test_fixtures_are_content_free(capture: str) -> None:
    for path in sorted((FIXTURES / capture).glob("*.pb")):
        raw = path.read_bytes()
        assert scrub.problems(raw) == [], path
        assert b"Bearer" not in raw
        assert b"fixture-key" not in raw


@pytest.mark.parametrize("capture", CAPTURES)
def test_versions_recorded(capture: str) -> None:
    v = versions(capture)
    name = "strands-agents" if lang(capture) == "py" else "@strands-agents/sdk"
    assert v[name] == capture.split("-")[1]


@pytest.mark.parametrize("capture", CAPTURES)
def test_call_counts(capture: str) -> None:
    models, tools = calls(capture)
    assert len(models) == 7  # 2 + 2 + 1 failed + 2
    assert len(tools) == 3  # lookup, lookup, failed charge
    assert sum(s.error for s in models) == 1


@pytest.mark.parametrize("capture", CAPTURES)
def test_agent_identity_on_every_call(capture: str) -> None:
    """``trace_attributes`` reach model and tool spans (Python from 1.19, TypeScript 1.20)."""
    models, tools = calls(capture)
    for s in models + tools:
        assert s.attrs["gen_ai.agent.id"] == "invoice-agent-1", s.file
        assert s.attrs["gen_ai.agent.name"] == "invoice_agent", s.file
    runs = [s for s in load(capture) if s.operation == "invoke_agent"]
    assert len(runs) == 4
    assert all(s.attrs["gen_ai.agent.name"] == "invoice_agent" for s in runs)


@pytest.mark.parametrize("capture", CAPTURES)
def test_provider_names_the_framework(capture: str) -> None:
    """Gap: Strands names itself (Python) or the service (TypeScript), not the provider."""
    models, _ = calls(capture)
    key = "gen_ai.provider.name" if mode(capture) == "latest" else "gen_ai.system"
    expected = "strands-agents" if lang(capture) == "py" else resource(capture)["service.name"]
    assert {s.attrs[key] for s in models} == {expected}


@pytest.mark.parametrize("capture", CAPTURES)
def test_model_calls(capture: str) -> None:
    models, _ = calls(capture)
    for s in models:
        assert s.attrs["gen_ai.request.model"] in {"gpt-e2e", "always-fails"}
        assert "gen_ai.response.id" not in s.attrs  # gap: no response id
        assert "gen_ai.response.model" not in s.attrs
        assert s.content("request") is not None, s.file
        if s.error:
            assert s.attrs["gen_ai.request.model"] == "always-fails"
            assert s.content("response") is None
            assert any(name == "exception" for name, _ in s.events)
        else:
            assert s.attrs["gen_ai.usage.input_tokens"] > 0
            assert s.attrs["gen_ai.usage.output_tokens"] > 0
            assert s.content("response") is not None, s.file


@pytest.mark.parametrize("capture", CAPTURES)
def test_tool_calls(capture: str) -> None:
    _, tools = calls(capture)
    assert [s.attrs["gen_ai.tool.name"] for s in tools] == [
        "lookup_invoice",
        "lookup_invoice",
        "charge_card",
    ]
    for s in tools:
        assert s.attrs["gen_ai.tool.call.id"] == CALL_ID
        failed = s.attrs["gen_ai.tool.name"] == "charge_card"
        messages = tool_content_as_messages(capture)
        assert (s.own_content("args") is None) == messages, s.file
        assert s.content("args") is not None, s.file
        if messages:
            for part in ("args", "result"):
                value = s.content(part)
                assert value is not None, s.file
                assert [e["name"] for e in value["events"]] == [
                    "gen_ai.client.inference.operation.details"
                ]
        if failed and not failed_tool_has_result(capture):
            assert s.content("result") is None
        else:
            assert s.content("result") is not None, s.file
        if failed:
            assert s.error
            assert s.attrs["gen_ai.tool.status"] == "error"
        else:
            assert not s.error


@pytest.mark.parametrize("capture", CAPTURES)
def test_no_schema_url_and_scope(capture: str) -> None:
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    for path in sorted((FIXTURES / capture).glob("*.pb")):
        req = ExportTraceServiceRequest.FromString(path.read_bytes())
        for rs in req.resource_spans:
            assert rs.schema_url == ""
            for ss in rs.scope_spans:
                assert ss.schema_url == ""
                assert ss.scope.name  # strands.telemetry.tracer, or the service name (TS)
