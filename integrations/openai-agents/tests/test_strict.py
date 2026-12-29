# SPDX-License-Identifier: Apache-2.0
"""Strict mode: calls declared before they run, refused when Undenia cannot record them."""

from __future__ import annotations

import sys
import threading
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from agents import Agent, RunConfig, RunHooks, Runner, function_tool
from agents.mcp import MCPServerStdio
from undenia.client import Client, TransportError, content_sha256

from openai_agents_undenia import (
    StrictRunHooks,
    UndeniaStrictModeError,
    UndeniaTracingProcessor,
    processor_from_env,
)
from openai_agents_undenia._mapping import (
    llm_request_before,
    response_only,
    tool_call_before,
)
from openai_agents_undenia._strict import Pending

from .conftest import MemoryTransport
from .fake_openai import ANSWER_TEXT, TOOL_ARGS
from .test_integration import PROMPT, RESULT, assert_no_leak, model


class GatedTransport(MemoryTransport):
    """Undenia that is up, down, slow, or refuses some kinds of events only."""

    def __init__(self) -> None:
        super().__init__()
        self.down = False
        self.refuse: set[str] = set()
        self.open = threading.Event()  # cleared: every send hangs until it is set again
        self.open.set()

    def send(self, batch: list[bytes]) -> None:
        self.open.wait()
        if self.down or any(k.encode() in line for line in batch for k in self.refuse):
            raise TransportError("Undenia unreachable", retryable=False)
        super().send(batch)


@pytest.fixture
def gated() -> GatedTransport:
    return GatedTransport()


@pytest.fixture
def strict(gated: GatedTransport) -> Iterator[UndeniaTracingProcessor]:
    """A strict processor as the SDK's only trace processor, restored afterwards."""
    from agents import tracing

    def make(agent_id: str, agent_name: str) -> Client:
        return Client(
            agent_id=agent_id,
            agent_name=agent_name,
            transport=gated,
            flush_interval=0.01,
            max_retries=0,
        )

    proc = UndeniaTracingProcessor(client_factory=make, strict=True)
    getter = getattr(tracing, "get_trace_processors", None)
    if getter is not None:
        before = list(getter())
    else:  # older SDKs: no public getter
        provider: Any = tracing.get_trace_provider()
        before = list(provider._multi_processor._processors)
    tracing.set_trace_processors([proc])
    yield proc
    tracing.set_trace_processors(before)
    proc.close(timeout=1.0)


def counted_tool(ran: list[str]) -> Any:
    @function_tool
    def lookup(query: str) -> str:
        """Look the weather up."""
        ran.append(query)
        return f"{RESULT} for {query}"

    return lookup


def events_of(proc: UndeniaTracingProcessor, transport: MemoryTransport) -> list[dict[str, Any]]:
    assert proc.flush(5.0)
    return transport.events


@pytest.mark.parametrize("api", ["responses", "chat"])
@pytest.mark.parametrize("stream", [False, True])
async def test_strict_records_each_call_once(
    strict: UndeniaTracingProcessor,
    gated: GatedTransport,
    fake_openai: str,
    api: str,
    stream: bool,
) -> None:
    ran: list[str] = []
    agent = Agent(name="Solo", model=model(fake_openai, api), tools=[counted_tool(ran)])
    config = RunConfig(workflow_name="desk")
    hooks = strict.run_hooks()
    if stream:
        result = Runner.run_streamed(agent, PROMPT, run_config=config, hooks=hooks)
        async for _ in result.stream_events():
            pass
    else:
        result = await Runner.run(agent, PROMPT, run_config=config, hooks=hooks)  # type: ignore[assignment]
    assert result.final_output == ANSWER_TEXT
    assert len(ran) == 1
    events = events_of(strict, gated)
    kinds = Counter(e["kind"] for e in events)
    assert kinds == {"llm.request": 2, "llm.response": 2, "mcp.call": 1, "mcp.result": 1}
    assert all(e["data"]["declared_before_call"] is True for e in events)
    requests = [e["data"] for e in events if e["kind"] == "llm.request"]
    responses = [e["data"] for e in events if e["kind"] == "llm.response"]
    assert [r["request_id"] for r in requests] == [r["request_id"] for r in responses]
    for request, response in zip(requests, responses, strict=True):
        assert request["parent_span_id"] == response["parent_span_id"]
        assert request["trace_id"] == response["trace_id"]
        assert request["model"] == response["model"] == "gpt-test"
        assert request["api"] == response["api"]
        assert response["request_body_sha256"] != content_sha256(b"")
    call = next(e for e in events if e["kind"] == "mcp.call")
    result_event = next(e for e in events if e["kind"] == "mcp.result")
    assert call["data"]["call_id"] == result_event["data"]["call_id"]
    assert call["data"]["call_id"] == result_event["data"]["span_id"]
    assert call["data"]["args_sha256"] == result_event["data"]["args_sha256"]
    assert call["data"]["args_sha256"] == content_sha256(_json(TOOL_ARGS))
    assert (call["data"]["server"], call["data"]["tool"]) == ("openai-agents:local", "lookup")
    assert {e["agent"]["id"] for e in events} == {"Solo"}
    kinds_in_order = [e["kind"] for e in events]
    assert kinds_in_order.index("mcp.call") < kinds_in_order.index("mcp.result")
    assert kinds_in_order[0] == "llm.request"
    stats = strict.stats
    assert (stats.strict_declared, stats.strict_refused, stats.errors) == (3, 0, 0)
    assert len(strict._pending_llm) == len(strict._pending_tools) == 0
    assert_no_leak(gated)


def _json(value: Any) -> str:
    import json

    return json.dumps(value)


async def test_strict_refuses_every_call_when_undenia_is_down(
    strict: UndeniaTracingProcessor, gated: GatedTransport, fake_openai: str
) -> None:
    from .fake_openai import FakeOpenAIHandler

    gated.down = True
    ran: list[str] = []
    name = "strict-down-model"
    agent = Agent(
        name="Solo", model=model(fake_openai, "responses", name), tools=[counted_tool(ran)]
    )
    with pytest.raises(UndeniaStrictModeError, match="strict mode"):
        await Runner.run(agent, PROMPT, hooks=strict.run_hooks())
    assert name not in FakeOpenAIHandler.seen_models  # no request reached the provider
    assert ran == []
    assert strict.stats.strict_refused == 1
    assert strict.stats.strict_declared == 0


async def test_strict_refuses_a_tool_it_cannot_record(
    strict: UndeniaTracingProcessor, gated: GatedTransport, fake_openai: str
) -> None:
    gated.refuse = {'"mcp.call"'}
    ran: list[str] = []
    agent = Agent(name="Solo", model=model(fake_openai, "responses"), tools=[counted_tool(ran)])
    with pytest.raises(Exception, match="strict mode"):  # the SDK may wrap the error
        await Runner.run(agent, PROMPT, hooks=strict.run_hooks())
    assert ran == []
    assert strict.stats.strict_refused == 1
    assert strict.stats.strict_declared == 1


async def test_strict_timeout_refuses_a_slow_undenia(
    strict: UndeniaTracingProcessor, gated: GatedTransport, fake_openai: str
) -> None:
    strict._strict_timeout = 0.2
    agent = Agent(name="Solo", model=model(fake_openai, "responses"))
    gated.open.clear()  # Undenia hangs: only the strict timeout can end the call
    try:
        with pytest.raises(UndeniaStrictModeError):
            await Runner.run(agent, PROMPT, hooks=strict.run_hooks())
    finally:
        gated.open.set()
    assert strict.stats.errors == 1
    assert "TimeoutError" in str(strict.stats.last_error)


async def test_strict_mcp_tool(
    strict: UndeniaTracingProcessor, gated: GatedTransport, fake_openai: str
) -> None:
    script = Path(__file__).resolve().parent / "mcp_server.py"
    params: Any = {"command": sys.executable, "args": [str(script)]}
    async with MCPServerStdio(params=params, name="notes") as server:
        agent = Agent(name="Notes", model=model(fake_openai, "responses"), mcp_servers=[server])
        result = await Runner.run(agent, PROMPT, hooks=strict.run_hooks())
    assert result.final_output == ANSWER_TEXT
    events = events_of(strict, gated)
    calls = [e["data"] for e in events if e["kind"] == "mcp.call"]
    results = [e["data"] for e in events if e["kind"] == "mcp.result"]
    # Listing tools is not gated (it runs nothing); the tool call is, and recorded once.
    assert [c["tool"] for c in calls].count("search_notes") == 1
    assert [r["tool"] for r in results].count("search_notes") == 1
    assert all("declared_before_call" not in c for c in calls if c["tool"] == "tools/list")
    search = next(c for c in calls if c["tool"] == "search_notes")
    assert search["declared_before_call"] is True
    assert search["server"] == "notes"
    assert {r["server"] for r in results} == {"notes"}
    assert_no_leak(gated)


async def test_hooks_pass_every_hook_to_the_application(
    strict: UndeniaTracingProcessor, gated: GatedTransport, fake_openai: str
) -> None:
    seen: list[str] = []

    class Mine(RunHooks[Any]):
        async def on_llm_start(self, *args: Any) -> None:
            seen.append("llm_start")

        async def on_tool_start(self, *args: Any) -> None:
            seen.append("tool_start")

        async def on_tool_end(self, *args: Any) -> None:
            seen.append("tool_end")

        async def on_agent_end(self, *args: Any) -> None:
            seen.append("agent_end")

    ran: list[str] = []
    agent = Agent(name="Solo", model=model(fake_openai, "chat"), tools=[counted_tool(ran)])
    hooks = strict.run_hooks(Mine())
    assert isinstance(hooks, StrictRunHooks)
    await Runner.run(agent, PROMPT, hooks=hooks)
    assert seen == ["llm_start", "tool_start", "tool_end", "llm_start", "agent_end"]


async def test_hooks_of_a_lenient_processor_only_pass_calls_on(
    processor: UndeniaTracingProcessor, fake_openai: str
) -> None:
    assert not processor.strict
    agent = Agent(name="Solo", model=model(fake_openai, "responses"))
    result = await Runner.run(agent, PROMPT, hooks=processor.run_hooks())
    assert result.final_output == ANSWER_TEXT
    assert processor.stats.strict_declared == 0


async def test_hooks_outside_a_trace(gated: GatedTransport) -> None:
    """Without tracing, calls are still gated; nothing is left waiting for a span."""

    def make(agent_id: str, agent_name: str) -> Client:
        return Client(agent_id=agent_id, transport=gated, flush_interval=0.01)

    proc = UndeniaTracingProcessor(
        client_factory=make, strict=True, agent_from=("workflow",), default_agent_id="fallback"
    )
    hooks = proc.run_hooks()
    agent = SimpleNamespace(name="Solo", model="gpt-x")
    await hooks.on_llm_start(None, agent, "SYSTEM-MARK", [{"role": "user", "content": PROMPT}])
    tool = SimpleNamespace(name="lookup")
    await hooks.on_tool_start(SimpleNamespace(tool_arguments="{}"), agent, tool)
    assert proc.flush(2.0)
    request, call = gated.events
    assert request["agent"]["id"] == "fallback"
    assert request["data"]["model"] == "gpt-x"
    assert "trace_id" not in request["data"]
    assert call["data"]["tool"] == "lookup"
    assert len(proc._pending_llm) == len(proc._pending_tools) == 0
    gated.down = True
    with pytest.raises(UndeniaStrictModeError):
        await hooks.on_llm_start(None, agent, "s", [])
    proc.close(timeout=1.0)


async def test_connector_error_fails_closed(gated: GatedTransport) -> None:
    errors: list[str] = []

    def broken(agent_id: str, agent_name: str) -> Client:
        raise RuntimeError("no client")

    proc = UndeniaTracingProcessor(client_factory=broken, strict=True, on_error=errors.append)
    with pytest.raises(UndeniaStrictModeError):
        await proc.run_hooks().on_llm_start(None, SimpleNamespace(name="a"), "s", [])
    assert errors == ["openai-agents-undenia: strict: RuntimeError"]


def test_fallback_correlation_by_tool_name(gated: GatedTransport) -> None:
    """A tool hook that ran outside the tool's span is matched by trace and tool name."""
    from openai_agents_undenia._mapping import SpanInfo

    proc = UndeniaTracingProcessor(strict=True, client_factory=lambda a, n: Client(agent_id=a))
    proc._pending_tools.push(("trace_1", "lookup"), "token-1")
    info = SpanInfo(trace_id="trace_1", span_id="span_9")
    assert proc._predeclared("function", info, SimpleNamespace(name="lookup")) == "token-1"
    assert proc._predeclared("function", info, SimpleNamespace(name="lookup")) is None
    assert proc._predeclared("handoff", info, None) is None
    lenient = UndeniaTracingProcessor(client_factory=lambda a, n: Client(agent_id=a))
    assert lenient._predeclared("function", info, None) is None
    proc.close(timeout=1.0)
    lenient.close(timeout=1.0)


def test_strict_configuration() -> None:
    with pytest.raises(ValueError, match="strict_timeout"):
        UndeniaTracingProcessor(strict=True, strict_timeout=0)
    with pytest.raises(ValueError, match="strict_timeout"):
        UndeniaTracingProcessor(strict_timeout=61)
    on = processor_from_env(
        {"UNDENIA_OPENAI_AGENTS_STRICT": " Yes ", "UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT": "0.5"}
    )
    assert on.strict and on._strict_timeout == 0.5
    off = processor_from_env({"UNDENIA_OPENAI_AGENTS_STRICT": "0"})
    assert not off.strict and off._strict_timeout == 2.0


# -- the mapping and the registry ----------------------------------------------------------


def test_request_and_call_before_hold_hashes_only() -> None:
    from agents import OpenAIChatCompletionsModel, OpenAIResponsesModel
    from openai import AsyncOpenAI

    client = AsyncOpenAI(base_url="http://127.0.0.1:9/v1", api_key="test-key-not-secret")
    chat = llm_request_before(
        request_id="r1",
        model=OpenAIChatCompletionsModel("gpt-x", client),
        instructions="SYSTEM-MARK",
        input_items=[{"role": "user", "content": PROMPT}],
        trace_id="t",
        parent_id="p",
        workflow="desk",
        sdk_version="0.0.1",
    )
    assert chat.kind == "llm.request"
    assert chat.data["api"] == "chat_completions"
    assert chat.data["api_host"] == "127.0.0.1:9"
    assert chat.data["provider"] == "openai-compatible"
    assert chat.data["via"] == {"name": "openai-agents", "version": "0.0.1"}
    responses = llm_request_before(
        request_id="r2",
        model=OpenAIResponsesModel("gpt-x", AsyncOpenAI(api_key="test-key-not-secret")),
        instructions=None,
        input_items="hi",
    )
    assert responses.data["api"] == "responses"
    assert responses.data["provider"] == "openai"
    named = llm_request_before(
        request_id="r3", model="anthropic/claude-x", instructions=None, input_items=[]
    )
    assert "api" not in named.data and named.data["provider"] == "anthropic"
    unknown = llm_request_before(request_id="r4", model=None, instructions=None, input_items=[])
    assert unknown.data["model"] == "unknown"
    call = tool_call_before(call_id="c1", tool="", server=None, arguments='{"q": "ARG-MARK"}')
    assert (call.data["tool"], call.data["server"]) == ("unknown", "openai-agents:local")
    raw = repr([chat.data, responses.data, call.data])
    for secret in ("SYSTEM-MARK", PROMPT, "ARG-MARK", "test-key"):
        assert secret not in raw


def test_response_only() -> None:
    from openai_agents_undenia import DeclaredEvent

    request = DeclaredEvent("llm.request", {"request_id": "span_1", "body_sha256": "h"})
    response = DeclaredEvent("llm.response", {"request_id": "span_1"})
    (only,) = response_only([request, response], "tok")
    assert only.data == {
        "request_id": "tok",
        "request_body_sha256": "h",
        "declared_before_call": True,
    }
    withheld = DeclaredEvent("llm.request", {"body_sha256": "e", "content_withheld": True})
    (only,) = response_only([withheld, DeclaredEvent("llm.response", {})], "tok")
    assert "request_body_sha256" not in only.data
    call = DeclaredEvent("mcp.call", {"call_id": "span_2"})
    (only,) = response_only([call, DeclaredEvent("mcp.result", {"call_id": "span_2"})], "span_2")
    assert only.data == {"call_id": "span_2", "declared_before_call": True}


def test_pending_is_fifo_per_key_and_bounded() -> None:
    p = Pending(size=3)
    p.push("a", "1")
    p.push("a", "2")
    p.push("b", "3")
    assert len(p) == 3
    assert p.pop("a") == "1"
    assert p.pop("a") == "2"
    assert p.pop("a") is None
    p.push("c", "4")
    p.push("c", "5")
    p.push("d", "6")  # over the bound: the oldest key goes
    assert p.pop("b") is None
    assert len(p) == 3
    assert p.pop("missing") is None
