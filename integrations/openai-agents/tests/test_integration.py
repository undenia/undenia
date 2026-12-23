# SPDX-License-Identifier: Apache-2.0
"""The real OpenAI Agents SDK, a fake provider on loopback, real function and MCP tools."""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from agents import (
    Agent,
    GuardrailFunctionOutput,
    InputGuardrailTripwireTriggered,
    OpenAIChatCompletionsModel,
    OpenAIResponsesModel,
    RunConfig,
    Runner,
    function_tool,
    input_guardrail,
)
from agents.mcp import MCPServerStdio
from openai import AsyncOpenAI
from undenia.client import Client, TransportError

from openai_agents_undenia import UndeniaTracingProcessor

from .conftest import MemoryTransport, trace_processors
from .fake_openai import ANSWER_TEXT, FAIL_MODEL, TOOL_ARG_VALUE

PROMPT = "PROMPT-MARK-4471 tell me the weather for dave"
RESULT = "RESULT-MARK-8812"
SECRETS = (PROMPT, "dave", ANSWER_TEXT, "sunny", TOOL_ARG_VALUE, "bob", RESULT, "BOOM-MARK")


@function_tool
def lookup(query: str) -> str:
    """Look the weather up."""
    return f"{RESULT} for {query}"


@function_tool
def broken(query: str) -> str:
    """A tool that fails."""
    raise ValueError("BOOM-MARK " + query)


def model(url: str, api: str, name: str = "gpt-test") -> Any:
    client = AsyncOpenAI(base_url=url, api_key="test-key-not-secret", max_retries=0)
    if api == "responses":
        return OpenAIResponsesModel(name, client)
    return OpenAIChatCompletionsModel(name, client)


def collect(processor: UndeniaTracingProcessor, transport: MemoryTransport) -> list[dict[str, Any]]:
    assert processor.flush(5.0)
    return transport.events


def assert_no_leak(transport: MemoryTransport) -> None:
    raw = transport.raw.decode()
    for secret in SECRETS:
        assert secret not in raw, secret


@pytest.mark.parametrize("api", ["responses", "chat"])
@pytest.mark.parametrize("stream", [False, True])
async def test_handoff_and_tool_run(
    installed: UndeniaTracingProcessor,
    transport: MemoryTransport,
    fake_openai: str,
    api: str,
    stream: bool,
) -> None:
    llm = model(fake_openai, api)
    specialist = Agent(name="Specialist", model=llm, tools=[lookup])
    triage = Agent(name="Triage", model=llm, handoffs=[specialist])
    config = RunConfig(workflow_name="desk")
    if stream:
        result = Runner.run_streamed(triage, PROMPT, run_config=config)
        async for _ in result.stream_events():
            pass
    else:
        result = await Runner.run(triage, PROMPT, run_config=config)  # type: ignore[assignment]
    assert result.final_output == ANSWER_TEXT
    events = collect(installed, transport)
    kinds = [e["kind"] for e in events]
    assert kinds.count("llm.request") == 3 and kinds.count("llm.response") == 3
    assert kinds.count("mcp.call") == 1 and kinds.count("mcp.result") == 1
    call = next(e for e in events if e["kind"] == "mcp.call")
    assert call["agent"]["id"] == "Specialist"
    assert call["data"]["server"] == "openai-agents:local"
    assert call["data"]["tool"] == "lookup"
    first = next(e for e in events if e["agent"]["id"] == "Triage")
    assert first["kind"] == "llm.request"
    assert first["data"]["api"] == ("responses" if api == "responses" else "chat_completions")
    assert first["data"]["workflow"] == "desk"
    assert any(e["data"].get("handoff_from") == "Triage" for e in events)
    assert all(e["data"]["via"]["name"] == "openai-agents" for e in events)
    assert all("source" not in e["data"] for e in events)
    assert all("content_withheld" not in e["data"] for e in events)
    assert_no_leak(transport)


async def test_sensitive_data_off(
    installed: UndeniaTracingProcessor, transport: MemoryTransport, fake_openai: str
) -> None:
    agent = Agent(name="Solo", model=model(fake_openai, "responses"), tools=[lookup])
    await Runner.run(agent, PROMPT, run_config=RunConfig(trace_include_sensitive_data=False))
    events = collect(installed, transport)
    assert len(events) == 6
    assert all(e["data"]["content_withheld"] is True for e in events)
    assert all(e["data"]["tokens_out"] == 3 for e in events if e["kind"] == "llm.response")
    assert_no_leak(transport)


async def test_failed_model_call(
    installed: UndeniaTracingProcessor, transport: MemoryTransport, fake_openai: str
) -> None:
    agent = Agent(name="Solo", model=model(fake_openai, "chat", FAIL_MODEL))
    with pytest.raises(Exception, match="400"):
        await Runner.run(agent, PROMPT)
    events = collect(installed, transport)
    assert [e["kind"] for e in events] == ["llm.request", "llm.response"]
    response = events[1]["data"]
    # Recent SDKs mark the span as failed; some older ones (0.17) leave the response empty.
    assert response.get("error") == "Error getting response" or response["response_missing"]
    assert "content_withheld" not in response
    assert "bad request" not in transport.raw.decode()


async def test_failed_tool_call(
    installed: UndeniaTracingProcessor, transport: MemoryTransport, fake_openai: str
) -> None:
    agent = Agent(name="Solo", model=model(fake_openai, "responses"), tools=[broken])
    await Runner.run(agent, PROMPT)
    events = collect(installed, transport)
    result = next(e for e in events if e["kind"] == "mcp.result")
    assert result["data"]["tool"] == "broken"
    assert result["data"]["error"].startswith("Error running tool")
    assert_no_leak(transport)


async def test_guardrail_tripwire(
    installed: UndeniaTracingProcessor, transport: MemoryTransport, fake_openai: str
) -> None:
    @input_guardrail
    async def no_weather(ctx: Any, agent: Any, data: Any) -> GuardrailFunctionOutput:
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=True)

    agent = Agent(
        name="Guarded",
        model=model(fake_openai, "responses"),
        input_guardrails=[no_weather],
    )
    with pytest.raises(InputGuardrailTripwireTriggered):
        await Runner.run(agent, PROMPT)
    events = collect(installed, transport)
    approvals = [e for e in events if e["kind"] == "approval.decided"]
    assert len(approvals) == 1
    assert approvals[0]["agent"]["id"] == "Guarded"
    assert approvals[0]["data"]["approver"] == "guardrail:no_weather"
    assert approvals[0]["data"]["decision"] == "denied"


async def test_mcp_server_tool(
    installed: UndeniaTracingProcessor, transport: MemoryTransport, fake_openai: str
) -> None:
    script = Path(__file__).resolve().parent / "mcp_server.py"
    params: Any = {"command": sys.executable, "args": [str(script)]}
    async with MCPServerStdio(params=params, name="notes") as server:
        agent = Agent(name="Notes", model=model(fake_openai, "responses"), mcp_servers=[server])
        result = await Runner.run(agent, PROMPT)
    assert result.final_output == ANSWER_TEXT
    events = collect(installed, transport)
    tools = [e for e in events if e["kind"] == "mcp.call"]
    assert {e["data"]["tool"] for e in tools} == {"tools/list", "search_notes"}
    assert all(e["data"]["server"] == "notes" for e in tools)
    assert "MCP-RESULT-MARK" not in transport.raw.decode()
    assert_no_leak(transport)


async def test_undenia_down_never_breaks_or_slows_the_run(fake_openai: str) -> None:
    from agents import tracing

    release = threading.Event()

    class Down:
        """A hung, then failing Undenia: each send blocks until released."""

        def send(self, batch: list[bytes]) -> None:
            release.wait()
            raise TransportError("down", retryable=True)

    def make(agent_id: str, agent_name: str) -> Client:
        return Client(agent_id=agent_id, transport=Down(), max_retries=1, backoff_base=0.01)

    proc = UndeniaTracingProcessor(client_factory=make)
    agent = Agent(name="Solo", model=model(fake_openai, "responses"), tools=[lookup])
    before = trace_processors()
    tracing.set_trace_processors([proc])
    try:
        # Every send hangs while the agent runs: the run completes anyway, so
        # the sends are off the agent's path (no timing involved).
        result = await Runner.run(agent, PROMPT)
        assert proc.stats.queued > 0 and proc.stats.sent == 0
    finally:
        tracing.set_trace_processors(before)
        release.set()
    assert result.final_output == ANSWER_TEXT
    assert proc.close(timeout=5.0)
    stats = proc.stats
    assert stats.sent == 0
    assert stats.dropped_after_retries == stats.queued
    assert stats.errors == 0
