# SPDX-License-Identifier: Apache-2.0
"""Mapping checks on the captured OpenLLMetry spans (no gateway needed).

Each capture (``gateway/tests/fixtures/otlp/openllmetry-*``) runs the four
cases of the story: a model call asking for a tool, the tool call and the
answer; the same streamed; a failed model call; a failed tool call. These
tests check, span by span, every attribute the receiver's GenAI table reads
(``gateway/src/otlp/tables.rs``), and pin the gaps design 0029 lists, so a
new OpenLLMetry release that changes them shows up here.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

import spans
from spans import SpanData

TOOL = "lookup_invoice"
# Where the content of the tool calls sits (the receiver tries them in this order).
GEN_AI_TOOL_CONTENT = ("gen_ai.tool.call.arguments", "gen_ai.tool.call.result")
TRACELOOP_CONTENT = ("traceloop.entity.input", "traceloop.entity.output")


@dataclass(frozen=True)
class Expect:
    provider: str
    model_calls: int
    # Tool spans the receiver maps, and tool spans OpenLLMetry emits.
    mapped_tools: int
    tool_spans: int
    # Where the tool's arguments and result are.
    tool_content: tuple[str, str]
    legacy: bool = False


EXPECT: dict[str, Expect] = {
    "openllmetry-openai": Expect("openai", 7, 3, 3, TRACELOOP_CONTENT),
    "openllmetry-openai-0.56": Expect("openai", 7, 3, 3, TRACELOOP_CONTENT),
    "openllmetry-openai-legacy": Expect("openai", 7, 3, 3, TRACELOOP_CONTENT, legacy=True),
    "openllmetry-anthropic": Expect("anthropic", 7, 3, 3, TRACELOOP_CONTENT),
    # The failed tool call raises out of the LangGraph run: no answer after it.
    "openllmetry-langchain": Expect("openai", 6, 3, 3, GEN_AI_TOOL_CONTENT),
    "openllmetry-mcp": Expect("openai", 7, 3, 3, TRACELOOP_CONTENT),
    # Only the MCP SDK's own spans, without content.
    "openllmetry-mcp2": Expect("openai", 7, 3, 0, TRACELOOP_CONTENT),
}


def test_every_capture_is_checked() -> None:
    assert sorted(EXPECT) == spans.CAPTURES


@pytest.fixture(params=sorted(EXPECT))
def capture(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def model_calls(all_spans: list[SpanData]) -> list[SpanData]:
    return [s for s in all_spans if s.is_model_call]


def tool_spans(all_spans: list[SpanData]) -> list[SpanData]:
    """OpenLLMetry's tool spans (``@tool``, LangChain and MCP instrumentations)."""
    return [s for s in all_spans if s.attrs.get("traceloop.span.kind") == "tool"]


def test_resource_names_the_application(capture: str) -> None:
    res = spans.resource(capture)
    assert str(res["service.name"]).startswith("openllmetry-")
    assert res["service.version"] == "1.0.0"
    assert "traceloop-sdk" in spans.versions(capture)


def test_model_calls_carry_what_the_receiver_maps(capture: str) -> None:
    exp = EXPECT[capture]
    calls = model_calls(spans.load(capture))
    assert len(calls) == exp.model_calls
    provider_key = "gen_ai.system" if exp.legacy else "gen_ai.provider.name"
    failed = [s for s in calls if s.error]
    assert len(failed) == 1
    for s in calls:
        assert s.attrs[provider_key] == exp.provider, s.name
        assert str(s.attrs["gen_ai.request.model"]).startswith("gpt-e2e")
        assert s.content("request") is not None, s.name
        if s.error:
            # Exception type in error.type, no answer: body_missing.
            assert s.attrs["error.type"]
            assert s.content("response") is None
            assert s.attrs["gen_ai.request.model"] == "gpt-e2e-fail"
            continue
        assert s.content("response") is not None, s.name
        assert s.attrs["gen_ai.response.model"] == "gpt-e2e"
        if capture == "openllmetry-langchain" and "gen_ai.response.id" not in s.attrs:
            # LangChain's streamed calls carry no response id.
            continue
        assert str(s.attrs["gen_ai.response.id"]).startswith(("chatcmpl-fake-", "msg_fake_"))
        assert s.attrs["gen_ai.usage.input_tokens"] in (11, 15)
        if not exp.legacy:
            assert s.attrs["gen_ai.response.finish_reasons"] in (["tool_call"], ["stop"])


def test_legacy_releases_flatten_messages() -> None:
    """Before 0.55: ``gen_ai.prompt.N.*`` / ``gen_ai.completion.N.*`` and
    ``llm.request.type``, which the receiver reads (prefix patterns)."""
    for s in model_calls(spans.load("openllmetry-openai-legacy")):
        assert s.attrs["llm.request.type"] == "chat"
        assert "gen_ai.operation.name" not in s.attrs
        assert "gen_ai.prompt.0.content" in s.attrs
        assert "gen_ai.input.messages" not in s.attrs
        if not s.error:
            assert any(k.startswith("gen_ai.completion.0.") for k in s.attrs)


def test_current_releases_use_message_attributes() -> None:
    for capture in ("openllmetry-openai", "openllmetry-openai-0.56", "openllmetry-anthropic"):
        for s in model_calls(spans.load(capture)):
            assert s.operation == "chat"
            assert "gen_ai.input.messages" in s.attrs
            assert not any(k.startswith("gen_ai.prompt.") for k in s.attrs)


def test_agent_decorator_names_every_span() -> None:
    """``@agent(name=...)`` copies ``gen_ai.agent.name`` onto every span below it."""
    for capture in (
        "openllmetry-openai",
        "openllmetry-openai-0.56",
        "openllmetry-anthropic",
        "openllmetry-mcp",
        "openllmetry-mcp2",
    ):
        for s in spans.load(capture):
            assert s.attrs.get("gen_ai.agent.name") == "invoice_agent", (capture, s.name)
            assert "gen_ai.agent.id" not in s.attrs


def test_langgraph_agent_id_is_the_run_id() -> None:
    """LangGraph's workflow span names the agent, but its ``gen_ai.agent.id``
    is the id of the run (``gen_ai.task.parent.id`` of its tasks), not a stable id: the receiver
    ignores it and knows the agent by its name."""
    all_spans = spans.load("openllmetry-langchain")
    workflows = [s for s in all_spans if s.attrs.get("traceloop.span.kind") == "workflow"]
    assert len(workflows) == 3
    ids = {s.attrs["gen_ai.agent.id"] for s in workflows}
    assert len(ids) == 3
    assert {s.attrs["gen_ai.agent.name"] for s in workflows} == {"invoice_agent"}
    tasks = {s.attrs.get("gen_ai.task.parent.id") for s in all_spans}
    assert ids <= tasks
    # Model calls do not name the agent: they inherit it from the workflow span.
    assert all("gen_ai.agent.name" not in s.attrs for s in model_calls(all_spans))


def test_tool_spans(capture: str) -> None:
    exp = EXPECT[capture]
    all_spans = spans.load(capture)
    tools = tool_spans(all_spans)
    assert len(tools) == exp.tool_spans
    assert sum(1 for s in all_spans if s.is_tool_call) == exp.mapped_tools
    if not tools:
        return
    assert len([s for s in tools if s.error]) == 1
    args_key, result_key = exp.tool_content
    for s in tools:
        assert s.attrs["traceloop.entity.name"] == TOOL
        assert args_key in s.attrs, s.name
        if not s.error or "mcp" in capture:
            assert result_key in s.attrs, s.name
        # No tool span carries the model's tool call id.
        assert "gen_ai.tool.call.id" not in s.attrs
    if capture not in ("openllmetry-openai-legacy", "openllmetry-mcp"):
        assert all(s.attrs["gen_ai.tool.name"] == TOOL for s in tools)


def test_tool_content() -> None:
    """``@tool`` and MCP spans hold the tool's input and output in
    ``traceloop.entity.input`` / ``traceloop.entity.output``. The LangChain
    instrumentation also writes ``gen_ai.tool.call.arguments`` / ``result``
    (whole callback payloads), which the receiver reads first."""
    for capture in ("openllmetry-openai", "openllmetry-anthropic", "openllmetry-mcp"):
        for s in tool_spans(spans.load(capture)):
            args = s.content("args")
            assert args is not None
            assert list(args["attributes"]) == ["traceloop.entity.input"]
            assert (s.content("result") is None) == ("traceloop.entity.output" not in s.attrs)
    for s in tool_spans(spans.load("openllmetry-langchain")):
        args = s.content("args")
        assert args is not None
        assert list(args["attributes"]) == ["gen_ai.tool.call.arguments"]
        assert "input_str" in str(s.attrs["gen_ai.tool.call.arguments"])
        assert s.attrs["traceloop.association.properties.lc_tool_call_id"].startswith("call_fake_")


def test_mcp_tool_spans() -> None:
    """The MCP instrumentation's ``<tool>.tool`` spans have no
    ``gen_ai.tool.name`` (only ``traceloop.span.kind=tool`` and
    ``traceloop.entity.name``), and on mcp 2.x the instrumentation does not
    start: only the MCP SDK's own client spans remain, with the tool name in
    the span name only."""
    tools = tool_spans(spans.load("openllmetry-mcp"))
    assert all("gen_ai.tool.name" not in s.attrs for s in tools)
    failed = [s for s in tools if s.error]
    assert '"is_error": true' in str(failed[0].attrs["traceloop.entity.output"])
    native = [
        s for s in spans.load("openllmetry-mcp2") if s.attrs.get("mcp.method.name") == "tools/call"
    ]
    assert len(native) == 3
    assert all(s.scope == "mcp-python-sdk" for s in native)
    assert all(s.name == f"MCP send tools/call {TOOL}" for s in native)
    assert all("gen_ai.tool.name" not in s.attrs for s in native)
    assert len([s for s in native if s.error]) == 1


def test_anthropic_streaming_counts_one_output_token_too_many() -> None:
    """OpenLLMetry adds the ``message_start`` event's output token to the
    streamed total (the provider said 6 and 3)."""
    calls = model_calls(spans.load("openllmetry-anthropic"))
    streamed = sorted(
        int(s.attrs["gen_ai.usage.output_tokens"])
        for s in calls
        if not s.error and "gen_ai.usage.output_tokens" in s.attrs
    )
    assert streamed == [3, 3, 4, 6, 6, 7]


def test_anthropic_sdk_spans_are_off() -> None:
    """The capture follows the guide: ``ANTHROPIC_OPEN_TELEMETRY=false``, so the
    Anthropic SDK's own spans (1.14+) do not duplicate OpenLLMetry's."""
    scopes = {s.scope for s in spans.load("openllmetry-anthropic")}
    assert "com.anthropic.sdk.python" not in scopes


def test_failed_calls_carry_an_exception_type(capture: str) -> None:
    for s in spans.load(capture):
        if s.error and (s.is_model_call or s.attrs.get("traceloop.span.kind") == "tool"):
            types = [e.get("exception.type") for n, e in s.events if n == "exception"]
            assert s.attrs.get("error.type") or types, s.name
