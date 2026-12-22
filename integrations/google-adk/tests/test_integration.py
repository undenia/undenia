# SPDX-License-Identifier: Apache-2.0
"""Integration tests: a real ADK runner, its own Gemini model class, a fake Gemini API.

No network beyond loopback and no Google key: ``GOOGLE_GEMINI_BASE_URL`` points
``google-genai`` at ``tests/fake_gemini.py``.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest
from google.adk.agents import LlmAgent
from google.adk.agents.run_config import RunConfig
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from undenia.client import Client, TransportError

from google_adk_undenia import LOCAL_SERVER, STRICT_REFUSAL_CODE, UndeniaPlugin

from .conftest import MemoryTransport
from .fake_gemini import ANSWER_TEXT, FAIL_MODEL, TOOL_ARG_VALUE, FakeGeminiHandler

PROMPT_TEXT = "PROMPT-MARK-3307 what is the weather for bob"
INSTRUCTION_TEXT = "INSTRUCTION-MARK-1188 answer briefly"
RESULT_TEXT = "RESULT-MARK-6620 sunny"
SECRETS = (PROMPT_TEXT, INSTRUCTION_TEXT, RESULT_TEXT, ANSWER_TEXT, TOOL_ARG_VALUE, "user-42")

pytestmark = pytest.mark.usefixtures("fake_gemini")

RAN: list[str] = []


def get_weather(query: str) -> dict[str, str]:
    """Return the weather for a place."""
    RAN.append(query)
    return {"forecast": RESULT_TEXT}


def broken_lookup(query: str) -> dict[str, str]:
    """A tool that always fails."""
    raise RuntimeError("TOOL-ERROR " + query)


class DownTransport:
    def send(self, batch: list[bytes]) -> None:
        raise TransportError("connection refused", retryable=False)


def plugin_for(transport: Any, **kw: Any) -> UndeniaPlugin:
    def factory(agent_id: str, agent_name: str) -> Client:
        return Client(
            agent_id=agent_id,
            agent_name=agent_name,
            transport=transport,
            flush_interval=0.01,
            max_retries=0,
        )

    return UndeniaPlugin(client_factory=factory, environ={}, strict_timeout=1.0, **kw)


async def run(
    plugin: UndeniaPlugin,
    *,
    model: str = "gemini-2.5-flash",
    tools: list[Any] | None = None,
    stream: bool = False,
    agent: Any = None,
) -> list[Any]:
    root = agent or LlmAgent(
        name="weather_agent", model=model, instruction=INSTRUCTION_TEXT, tools=tools or []
    )
    runner = Runner(
        app_name="weather_app",
        agent=root,
        session_service=InMemorySessionService(),
        plugins=[plugin],
    )
    session = await runner.session_service.create_session(app_name="weather_app", user_id="user-42")
    events = []
    # StreamingMode is not re-exported the same way by every ADK release.
    mode = type(RunConfig().streaming_mode)
    config = RunConfig(streaming_mode=mode.SSE if stream else mode.NONE)
    message = types.Content(role="user", parts=[types.Part(text=PROMPT_TEXT)])
    async for event in runner.run_async(
        user_id="user-42", session_id=session.id, new_message=message, run_config=config
    ):
        events.append(event)
    close = getattr(runner, "close", None)
    if close is not None:
        await close()
    return events


def final_text(events: list[Any]) -> str:
    texts = []
    for e in events:
        if getattr(e, "partial", None):
            continue
        for part in e.content.parts if e.content and e.content.parts else []:
            if part.text:
                texts.append(part.text)
    return "".join(texts)


def assert_no_secrets(transport: MemoryTransport) -> None:
    raw = transport.raw.decode()
    for secret in SECRETS:
        assert secret not in raw, secret


@pytest.mark.parametrize("stream", [False, True])
async def test_tool_turn_declared_in_order(
    stream: bool, plugin: UndeniaPlugin, transport: MemoryTransport
) -> None:
    RAN.clear()
    events = await run(plugin, tools=[get_weather], stream=stream)
    assert ANSWER_TEXT in final_text(events)
    assert RAN == [TOOL_ARG_VALUE]
    assert plugin.flush(2)
    got = transport.events
    assert [e["kind"] for e in got] == [
        "llm.request",
        "llm.response",
        "mcp.call",
        "mcp.result",
        "llm.request",
        "llm.response",
    ]
    assert {e["agent"]["id"] for e in got} == {"weather_app/weather_agent"}
    req, resp, call, result = (e["data"] for e in got[:4])
    assert req["request_id"] == resp["request_id"]
    assert resp["tokens_in"] == 11 and resp["tokens_out"] == 3
    assert call["server"] == LOCAL_SERVER and call["tool"] == "get_weather"
    assert call["call_id"] == result["call_id"]
    assert result["status"] == "ok"
    if stream:
        assert got[5]["data"]["chunks"] == 2
        assert req["streaming"] == "sse"
    assert plugin.stats.errors == 0
    assert plugin.stats.unmatched == 0
    assert_no_secrets(transport)


async def test_failed_model_call(plugin: UndeniaPlugin, transport: MemoryTransport) -> None:
    with pytest.raises(Exception, match="400"):
        await run(plugin, model=FAIL_MODEL)
    assert plugin.flush(2)
    request, response = (e["data"] for e in transport.events)
    assert response["request_id"] == request["request_id"]
    assert response["error"] == "ClientError"
    assert response["error_code"] == 400
    assert response["error_status"] == "INVALID_ARGUMENT"
    assert "model refused" not in transport.raw.decode()


async def test_failed_tool_call(plugin: UndeniaPlugin, transport: MemoryTransport) -> None:
    with pytest.raises(RuntimeError):
        await run(plugin, tools=[broken_lookup])
    assert plugin.flush(2)
    result = transport.events[-1]["data"]
    assert transport.events[-1]["kind"] == "mcp.result"
    assert result["status"] == "error" and result["error"] == "RuntimeError"
    assert "TOOL-ERROR" not in transport.raw.decode()


async def test_sub_agents_get_their_own_identity(
    plugin: UndeniaPlugin, transport: MemoryTransport
) -> None:
    from google.adk.tools.agent_tool import AgentTool

    helper = LlmAgent(name="helper", model="gemini-2.5-flash", instruction=INSTRUCTION_TEXT)
    root = LlmAgent(
        name="coordinator",
        model="gemini-2.5-flash",
        instruction=INSTRUCTION_TEXT,
        tools=[AgentTool(agent=helper)],
    )
    events = await run(plugin, agent=root)
    assert ANSWER_TEXT in final_text(events)
    assert plugin.flush(2)
    ids = {e["agent"]["id"] for e in transport.events}
    assert "weather_app/coordinator" in ids
    calls = [e["data"] for e in transport.events if e["kind"] == "mcp.call"]
    assert calls[0]["tool"] == "helper" and calls[0]["tool_type"] == "AgentTool"
    assert_no_secrets(transport)


async def test_mcp_tool_server_named(plugin: UndeniaPlugin, transport: MemoryTransport) -> None:
    if importlib.util.find_spec("mcp") is None:  # pragma: no cover - mcp is a dev dependency
        pytest.skip("mcp not installed")
    try:
        from google.adk.tools.mcp_tool import mcp_toolset
    except ImportError as exc:  # pragma: no cover - ADK and mcp releases that do not match
        pytest.skip(f"this ADK cannot load the installed mcp: {exc}")
    toolset_class: Any = getattr(mcp_toolset, "McpToolset", None)
    if toolset_class is None:  # pragma: no cover - ADK before 1.10
        # `MCPToolset` closes its stdio session with an anyio cancel scope that
        # cancels the calling task: the test cannot finish cleanly there.
        pytest.skip("MCPToolset of this ADK release cancels its caller on close")
    from mcp import StdioServerParameters

    try:
        from google.adk.tools.mcp_tool.mcp_session_manager import StdioConnectionParams

        params: Any = StdioConnectionParams(
            server_params=StdioServerParameters(
                command=sys.executable, args=[str(Path(__file__).with_name("mcp_server.py"))]
            ),
            timeout=30,
        )
    except ImportError:  # pragma: no cover - ADK releases before StdioConnectionParams
        params = StdioServerParameters(
            command=sys.executable, args=[str(Path(__file__).with_name("mcp_server.py"))]
        )
    toolset = toolset_class(connection_params=params)
    try:
        events = await run(plugin, tools=[toolset])
    finally:
        await toolset.close()
    assert ANSWER_TEXT in final_text(events)
    assert plugin.flush(2)
    call = next(e["data"] for e in transport.events if e["kind"] == "mcp.call")
    result = next(e["data"] for e in transport.events if e["kind"] == "mcp.result")
    exe = Path(sys.executable).name
    assert call["server"] == f"mcp:stdio:{exe}"
    assert call["tool"] == "search_notes"
    assert call["tool_type"].lower() == "mcptool"  # `MCPTool` in some releases
    assert result["status"] == "ok"
    assert "MCP-RESULT-MARK" not in transport.raw.decode()


async def test_undenia_down_does_not_break_adk() -> None:
    RAN.clear()
    plugin = plugin_for(DownTransport())
    events = await run(plugin, tools=[get_weather])
    assert ANSWER_TEXT in final_text(events)
    assert RAN == [TOOL_ARG_VALUE]
    plugin.flush(2)
    assert plugin.stats.dropped_after_retries >= 1
    plugin.shutdown(1)


async def test_strict_blocks_tool_when_undenia_is_down() -> None:
    RAN.clear()
    plugin = plugin_for(DownTransport(), strict="tools")
    events = await run(plugin, tools=[get_weather])
    assert RAN == []  # the tool never ran
    responses = [
        p.function_response.response
        for e in events
        if e.content and e.content.parts
        for p in e.content.parts
        if p.function_response
    ]
    assert responses and "strict mode" in str(responses[0])
    assert plugin.stats.strict_refused == 1
    plugin.shutdown(1)


async def test_strict_lets_tool_run_when_undenia_accepts(transport: MemoryTransport) -> None:
    RAN.clear()
    plugin = plugin_for(transport, strict=True)
    events = await run(plugin, tools=[get_weather])
    assert RAN == [TOOL_ARG_VALUE]
    assert ANSWER_TEXT in final_text(events)
    plugin.flush(2)
    assert plugin.stats.strict_declared == 3  # two model calls and one tool call
    assert_no_secrets(transport)
    plugin.shutdown(1)


async def test_strict_blocks_model_call_when_undenia_is_down() -> None:
    before = len(FakeGeminiHandler.seen_models)
    plugin = plugin_for(DownTransport(), strict="models")
    events = await run(plugin, tools=[get_weather])
    assert len(FakeGeminiHandler.seen_models) == before  # nothing reached the provider
    assert any(getattr(e, "error_code", None) == STRICT_REFUSAL_CODE for e in events)
    assert plugin.stats.strict_refused == 1
    plugin.shutdown(1)


def test_runs_inside_a_running_loop_without_blocking() -> None:
    """The callbacks are coroutines: a slow Undenia does not block other tasks."""

    async def main() -> int:
        ticks = 0

        async def ticker() -> None:
            nonlocal ticks
            while True:
                ticks += 1
                await asyncio.sleep(0.01)

        task = asyncio.create_task(ticker())

        class Slow:
            def send(self, batch: list[bytes]) -> None:
                import time

                time.sleep(0.5)

        plugin = plugin_for(Slow(), strict=True)
        await run(plugin)
        task.cancel()
        plugin.shutdown(2)
        return ticks

    assert asyncio.run(main()) >= 20
