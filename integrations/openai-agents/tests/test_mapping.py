# SPDX-License-Identifier: Apache-2.0
"""The mapping, on spans recorded from the real SDK (``fixtures/spans.json``)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from agents.tracing import span_data as sd
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from undenia.client import content_sha256, sanitize_data

from openai_agents_undenia import SpanInfo, build_events, guardrail_approval
from openai_agents_undenia._mapping import (
    LOCAL_SERVER,
    api_host,
    content_hash,
    error_fields,
    provider_for,
    to_jsonable,
)

from .spans import RecordedSpan, scenario, scenario_names

EMPTY_SHA = content_sha256(b"")
MARKERS = (
    "PROMPT-MARK",
    "ANSWER-MARK",
    "ARG-MARK",
    "RESULT-MARK",
    "BOOM-MARK",
    "MCP-RESULT-MARK",
    "carol",
    "bob",
    "sunny",
    "/v1",  # the base URL's host is kept, never its path
)


def info(span: RecordedSpan, workflow: str | None = "weather-desk") -> SpanInfo:
    return SpanInfo(
        trace_id=span.trace_id,
        span_id=span.span_id,
        parent_id=span.parent_id,
        started_at=span.started_at,
        ended_at=span.ended_at,
        error=span.error,
        workflow=workflow,
    )


def events_of(name: str) -> list[Any]:
    workflow, spans = scenario(name)
    out = []
    for span in spans:
        out += build_events(span.span_data, info(span, workflow), sdk_version="0.0-test")
    return out


def wire(events: list[Any]) -> str:
    return json.dumps([sanitize_data(e.data) for e in events])


def test_fixtures_cover_every_case() -> None:
    assert set(scenario_names()) >= {
        "responses_tool",
        "responses_stream",
        "responses_failed",
        "chat_broken_tool",
        "chat_stream",
        "responses_withheld",
        "chat_withheld",
        "mcp",
    }


@pytest.mark.parametrize("name", ["responses_tool", "responses_stream"])
def test_responses_run(name: str) -> None:
    workflow, spans = scenario(name)
    events = events_of(name)
    kinds = [e.kind for e in events]
    assert kinds == ["llm.request", "llm.response"] * 2 + ["mcp.call", "mcp.result"] + [
        "llm.request",
        "llm.response",
    ]
    responses = [s for s in spans if s.span_data.type == "response"]
    req, resp = events[0].data, events[1].data
    assert req["api"] == "responses"
    assert req["provider"] == "openai"
    assert req["model"] == "gpt-test"
    assert req["request_id"] == responses[0].span_id == resp["request_id"]
    assert resp["response_id"] == responses[0].span_data.response.id
    assert req["body_sha256"] == content_hash(responses[0].span_data.input)
    assert req["body_sha256"] != EMPTY_SHA
    assert resp["body_sha256"] == content_sha256(to_jsonable(responses[0].span_data.response))
    assert (req["tokens_in"], req["tokens_out"]) == (11, 0)
    assert (resp["tokens_in"], resp["tokens_out"]) == (11, 3)
    assert req["via"] == {"name": "openai-agents", "version": "0.0-test"}
    assert req["workflow"] == workflow == "weather-desk"
    assert req["trace_id"] == spans[0].trace_id
    assert req["started_at"].endswith("Z") and req["ended_at"] >= req["started_at"]
    assert "source" not in req and "content_withheld" not in req
    call, result = events[4].data, events[5].data
    fn = next(s for s in spans if s.span_data.type == "function")
    assert call["server"] == LOCAL_SERVER == result["server"]
    assert call["tool"] == "lookup"
    assert call["call_id"] == fn.span_id
    assert call["args_sha256"] == content_sha256(fn.span_data.input)  # the raw JSON string
    assert result["result_sha256"] == content_hash(fn.span_data.output)
    assert "error" not in result


def test_failed_model_call() -> None:
    events = events_of("responses_failed")
    assert [e.kind for e in events] == ["llm.request", "llm.response"]
    req, resp = events[0].data, events[1].data
    assert resp["error"] == "Error getting response"
    assert resp["body_sha256"] == EMPTY_SHA
    assert resp["tokens_out"] == 0
    assert "content_withheld" not in resp
    assert req["model"] == "unknown"  # the SDK records no response, hence no model
    assert "bad request" not in wire(events)


def test_chat_completions_and_failed_tool() -> None:
    _, spans = scenario("chat_broken_tool")
    events = events_of("chat_broken_tool")
    gens = [e for e in events if e.kind.startswith("llm.")]
    assert len(gens) == 6
    req = gens[0].data
    assert req["api"] == "chat_completions"
    assert req["provider"] == "openai-compatible"
    assert req["api_host"].startswith("127.0.0.1:")
    gen = next(s for s in spans if s.span_data.type == "generation")
    assert req["body_sha256"] == content_hash(gen.span_data.input)
    assert gens[1].data["body_sha256"] == content_hash(gen.span_data.output)
    result = next(e for e in events if e.kind == "mcp.result").data
    assert result["tool"] == "broken"
    assert result["error"] == "Error running tool (non-fatal)"
    w = wire(events)
    assert "BOOM-MARK" not in w and "redacted" not in w


def test_streamed_chat_completions() -> None:
    events = events_of("chat_stream")
    assert [e.kind for e in events].count("llm.response") == 3
    assert all(e.data["tokens_in"] == 11 for e in events if e.kind == "llm.response")


@pytest.mark.parametrize("name", ["responses_withheld", "chat_withheld"])
def test_sensitive_data_off_marks_content_withheld(name: str) -> None:
    events = events_of(name)
    assert events
    for event in events:
        assert event.data["content_withheld"] is True, event
        for key in ("body_sha256", "args_sha256", "result_sha256"):
            if key in event.data:
                assert event.data[key] == EMPTY_SHA
    llm = [e for e in events if e.kind == "llm.response"]
    assert all(e.data["tokens_out"] == 3 for e in llm)  # usage is still there
    result = [e for e in events if e.kind == "mcp.result"]
    assert result and "result_missing" not in result[0].data


def test_mcp_tool_and_listing() -> None:
    _, spans = scenario("mcp")
    events = events_of("mcp")
    listing = [e for e in events if e.data.get("tool") == "tools/list"]
    assert len(listing) == 4  # two listings, one call + one result each
    assert listing[0].kind == "mcp.call" and listing[0].data["server"] == "notes"
    assert listing[0].data["args_sha256"] == content_sha256({})
    first = next(s for s in spans if s.span_data.type == "mcp_tools")
    assert listing[1].data["result_sha256"] == content_hash(first.span_data.result)
    call = next(e for e in events if e.kind == "mcp.call" and e.data["tool"] == "search_notes")
    assert call.data["server"] == "notes"


def test_no_content_is_copied_from_any_recorded_span() -> None:
    for name in scenario_names():
        w = wire(events_of(name))
        for marker in MARKERS:
            assert marker not in w, (name, marker)


def test_ignored_span_types() -> None:
    _, spans = scenario("responses_tool")
    for span in spans:
        if span.span_data.type in {"agent", "turn", "task", "handoff", "guardrail", "custom"}:
            assert build_events(span.span_data, info(span)) == []
    custom = sd.CustomSpanData(name="x", data={"prompt": "PROMPT-MARK"})
    assert build_events(custom, SpanInfo(trace_id="t", span_id="s")) == []


def test_guardrail_approval_only_when_triggered() -> None:
    passed = sd.GuardrailSpanData(name="polite", triggered=False)
    assert guardrail_approval(passed, SpanInfo(trace_id="t", span_id="s")) is None
    fired = sd.GuardrailSpanData(name="polite", triggered=True)
    approval = guardrail_approval(fired, SpanInfo(trace_id="t", span_id="s1"), sdk_version="1")
    assert approval is not None
    assert approval.kind == "approval.decided"
    assert approval.data["decision"] == "denied"
    assert approval.data["approver"] == "guardrail:polite"
    assert approval.data["request_id"] == "s1"
    assert approval.data["action"] == "guardrail"
    assert approval.data["automated"] is True
    assert guardrail_approval(sd.HandoffSpanData("a", "b"), SpanInfo("t", "s")) is None


def test_transcription_and_speech() -> None:
    stt = sd.TranscriptionSpanData(
        input="QVVESU8=", output="TRANSCRIPT-MARK", model="whisper-1", model_config={}
    )
    req, resp = build_events(stt, SpanInfo(trace_id="t", span_id="s"))
    assert req.data["api"] == "transcription" and req.data["provider"] == "openai"
    assert req.data["body_sha256"] == content_sha256("QVVESU8=")
    assert resp.data["body_sha256"] == content_sha256("TRANSCRIPT-MARK")
    tts = sd.SpeechSpanData(
        input="SPEECH-MARK",
        output=None,
        model="tts-1",
        model_config={"base_url": "https://api.openai.com/v1"},
    )
    req, resp = build_events(tts, SpanInfo(trace_id="t", span_id="s"))
    assert req.data["provider"] == "openai" and req.data["api_host"] == "api.openai.com"
    assert resp.data["response_missing"] is True and "content_withheld" not in resp.data
    assert "SPEECH-MARK" not in wire([req, resp])


def test_generation_details() -> None:
    gen = sd.GenerationSpanData(
        input=[{"role": "user", "content": "x"}],
        output=None,
        model="anthropic/claude-test",
        model_config={},
        usage={"input_tokens": 4.0, "output_tokens": True},
    )
    req, resp = build_events(gen, SpanInfo(trace_id="t", span_id="s", parent_id="p"))
    assert req.data["provider"] == "anthropic"
    assert req.data["parent_span_id"] == "p"
    assert req.data["tokens_in"] == 4 and resp.data["tokens_out"] == 0
    # A request without its response, and no error: older SDKs do not mark failures.
    assert resp.data["response_missing"] is True and "content_withheld" not in resp.data
    failed = build_events(gen, SpanInfo("t", "s", error={"message": "Error getting response"}))
    assert "content_withheld" not in failed[1].data
    assert "response_missing" not in failed[1].data
    unknown = sd.GenerationSpanData(input=None, output=None, model=None)
    req, resp = build_events(unknown, SpanInfo("t", "s"))
    assert req.data["provider"] == "unknown" and req.data["model"] == "unknown"
    assert req.data["content_withheld"] is True and resp.data["content_withheld"] is True


def test_function_without_result() -> None:
    fn = sd.FunctionSpanData(name="", input="{}", output=None)
    call, result = build_events(fn, SpanInfo("t", "s"))
    assert call.data["tool"] == "unknown"
    assert result.data["result_missing"] is True
    assert result.data["result_sha256"] == EMPTY_SHA


def test_error_messages_are_allowlisted() -> None:
    assert error_fields(None) == {}
    assert error_fields({"message": "Error running tool"}) == {"error": "Error running tool"}
    assert error_fields({"message": "Error: customer carol owes 12"}) == {"error": "error"}
    assert error_fields({"message": None, "data": {"x": 1}}) == {"error": "error"}


def test_helpers() -> None:
    assert api_host("https://user:pw@example.com:8443/v1?key=abc") == "example.com:8443"
    assert api_host("example.com/path") == "example.com"
    assert api_host(None) is None
    assert api_host("") is None
    assert api_host("http://[::1") is None
    assert api_host("https://") is None
    assert provider_for("api.openai.com", None, "x") == "openai"
    assert provider_for("x.openai.azure.com", None, "x") == "azure-openai"
    assert provider_for(None, "/model", "dflt") == "dflt"
    assert to_jsonable(b"abc") == content_sha256(b"abc")
    assert to_jsonable((1, {"a": None})) == [1, {"a": None}]

    class Odd:
        def model_dump(self, mode: str) -> Any:
            raise RuntimeError("no")

        def __str__(self) -> str:
            return "odd"

    assert to_jsonable(Odd()) == "odd"
    deep: Any = []
    for _ in range(60):
        deep = [deep]
    assert "<nested too deeply>" in json.dumps(to_jsonable(deep))


def test_time_formats() -> None:
    span = SpanInfo("t", "s", started_at="2026-12-22T10:00:00.5", ended_at="not a time")
    gen = sd.GenerationSpanData(input=[], output=[], model="m")
    req, _ = build_events(gen, span)
    assert req.data["started_at"] == "2026-12-22T10:00:00.500000000Z"
    assert "ended_at" not in req.data


def test_labels_are_cut() -> None:
    fn = sd.FunctionSpanData(name="é" * 300, input="{}", output="ok")
    call, _ = build_events(fn, SpanInfo("t" * 300, "s"))
    assert len(call.data["tool"].encode()) <= 256
    assert len(call.data["trace_id"]) == 256


SKELETON = wire(
    build_events(sd.GenerationSpanData(input=[], output=[], model="m"), SpanInfo("trace", "span"))
    + build_events(sd.FunctionSpanData(name="t", input="", output=""), SpanInfo("trace", "span"))
    + build_events(
        sd.FunctionSpanData(name="t", input="", output="", mcp_data={"server": "s"}),
        SpanInfo("trace", "span"),
    )
    + build_events(sd.MCPListToolsSpanData(server="s", result=[]), SpanInfo("trace", "span"))
    + build_events(sd.ResponseSpanData(), SpanInfo("trace", "span"))
    + build_events(sd.TranscriptionSpanData(model="m"), SpanInfo("trace", "span"))
)


@settings(max_examples=60, deadline=None)  # type: ignore[untyped-decorator]
@given(  # type: ignore[untyped-decorator]
    prompt=st.text(min_size=12, max_size=200),
    answer=st.text(min_size=12, max_size=200),
    args=st.text(min_size=12, max_size=80),
    result=st.text(min_size=12, max_size=80),
)
def test_property_no_content_leaks(prompt: str, answer: str, args: str, result: str) -> None:
    spans = [
        sd.GenerationSpanData(
            input=[{"role": "user", "content": prompt}],
            output=[{"role": "assistant", "content": answer}],
            model="m",
        ),
        sd.ResponseSpanData(input=prompt),
        sd.FunctionSpanData(name="t", input=args, output=result),
        sd.FunctionSpanData(
            name="t", input=args, output={"text": result}, mcp_data={"server": "s"}
        ),
        sd.MCPListToolsSpanData(server="s", result=[result]),
        sd.TranscriptionSpanData(input=prompt, output=answer, model="m"),
    ]
    events = []
    for span in spans:
        events += build_events(span, SpanInfo("trace", "span"))
    w = wire(events)
    for value in (prompt, answer, args, result):
        needle = json.dumps(value)[1:-1]
        # A value that is part of the event's own labels ("openai-agents") proves nothing.
        assume(needle not in SKELETON)
        assert needle not in w
