# SPDX-License-Identifier: Apache-2.0
"""A real CrewAI crew, a real tool and a fake OpenAI-compatible provider: no network, no key."""

from __future__ import annotations

import importlib.util
import socket
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from undenia.client import Client, content_sha256

from .conftest import MemoryTransport, in_call_order, wait_for
from .fake_provider import ANSWER_TEXT, FAIL_MODEL, TOOL_ARG_TEXT, FakeProvider, fake_provider

pytestmark = pytest.mark.integration

PROMPT = "PROMPT-MARK-7731 count the words of the customer file"
BACKSTORY = "BACKSTORY-MARK-1180 works for alice@example.com"
RESULT_MARK = "TOOL-RESULT-MARK"
MCP_SERVER = Path(__file__).resolve().parent / "mcp_server.py"
MARKS = (
    PROMPT,
    BACKSTORY,
    "alice@example.com",
    ANSWER_TEXT,
    TOOL_ARG_TEXT,
    RESULT_MARK,
    "TOOL-ERROR-MARK",
    "MCP-RESULT-MARK",
    "test-key-not-real",
    "bad request",
)


@pytest.fixture(scope="module")
def provider() -> Iterator[FakeProvider]:
    with fake_provider() as p:
        yield p


def _word_count_tool() -> Any:
    from crewai.tools import tool

    @tool("word_count")  # type: ignore[untyped-decorator]
    def word_count(text: str) -> str:
        """Count the words in a text."""
        return f"{RESULT_MARK} {len(text.split())} words"

    return word_count


def _broken_tool() -> Any:
    from crewai.tools import tool

    @tool("broken_tool")  # type: ignore[untyped-decorator]
    def broken_tool(text: str) -> str:
        """A tool that always fails."""
        raise RuntimeError("TOOL-ERROR-MARK " + text)

    return broken_tool


def _crew(
    provider: FakeProvider,
    *,
    model: str = "gpt-fake",
    tools: Any = None,
    mcps: Any = None,
    stream: bool = False,
    is_litellm: bool = False,
) -> Any:
    from crewai import LLM, Agent, Crew, Task

    llm = LLM(
        model=f"openai/{model}",
        base_url=provider.base_url,
        api_key="test-key-not-real",
        stream=stream,
        max_retries=0,
        is_litellm=is_litellm,
    )
    extra: dict[str, Any] = {"mcps": mcps} if mcps else {}
    agent = Agent(
        role="Researcher",
        goal="count words",
        backstory=BACKSTORY,
        llm=llm,
        tools=tools if tools is not None else [_word_count_tool()],
        max_iter=3,
        **extra,
    )
    task = Task(name="count-task", description=PROMPT, expected_output="a number", agent=agent)
    return Crew(name="audit-crew", agents=[agent], tasks=[task])


def _settle(listener: Any, transport: MemoryTransport, count: int) -> list[dict[str, Any]]:
    listener.flush(timeout=10.0)
    assert wait_for(lambda: len(transport.events) >= count, timeout=10.0), transport.events
    time.sleep(0.1)
    return transport.events


def _assert_no_content(transport: MemoryTransport) -> None:
    raw = transport.raw
    for mark in MARKS:
        assert mark not in raw, mark


@pytest.mark.parametrize("stream", [False, True])
def test_crew_with_local_tool(
    provider: FakeProvider, make_listener: Any, transport: MemoryTransport, stream: bool
) -> None:
    listener = make_listener()
    result = _crew(provider, stream=stream).kickoff()
    assert ANSWER_TEXT in str(result)
    events = in_call_order(_settle(listener, transport, 6))
    assert [e["kind"] for e in events] == [
        "llm.request",
        "llm.response",
        "mcp.call",
        "mcp.result",
        "llm.request",
        "llm.response",
    ]
    assert {e["agent"]["id"] for e in events} == {"audit-crew/Researcher"}
    assert {e["data"]["task"] for e in events} == {"count-task"}
    call, result_event = events[2]["data"], events[3]["data"]
    assert (call["server"], call["tool"]) == ("crewai:local", "word_count")
    assert call["args_sha256"] == content_sha256({"text": TOOL_ARG_TEXT})
    assert result_event["result_sha256"] == content_sha256(f"{RESULT_MARK} 4 words")
    assert events[0]["data"]["model"] == "gpt-fake"
    assert events[0]["data"]["provider"] == "openai"
    _assert_no_content(transport)
    assert listener.stats.errors == 0


def test_failed_model_call(
    provider: FakeProvider, make_listener: Any, transport: MemoryTransport
) -> None:
    listener = make_listener()
    with pytest.raises(Exception) as caught:  # noqa: PT011 - CrewAI's own error, unchanged
        _crew(provider, model=FAIL_MODEL).kickoff()
    assert "400" in str(caught.value)
    events = _settle(listener, transport, 2)
    responses = [e["data"] for e in events if e["kind"] == "llm.response"]
    assert responses
    assert all(r["error_code"] == "400" for r in responses)
    assert len(responses) == len([e for e in events if e["kind"] == "llm.request"])
    _assert_no_content(transport)


def test_failed_tool(
    provider: FakeProvider, make_listener: Any, transport: MemoryTransport
) -> None:
    listener = make_listener()
    _crew(provider, tools=[_broken_tool()]).kickoff()
    events = in_call_order(_settle(listener, transport, 6))
    result = next(e["data"] for e in events if e["kind"] == "mcp.result")
    assert result["error"] == "RuntimeError"
    assert result["tool"] == "broken_tool"
    _assert_no_content(transport)


def test_mcp_tool(provider: FakeProvider, make_listener: Any, transport: MemoryTransport) -> None:
    from crewai.mcp import MCPServerStdio

    listener = make_listener()
    server = MCPServerStdio(command=sys.executable, args=[str(MCP_SERVER)])
    _crew(provider, tools=[], mcps=[server]).kickoff()
    events = _settle(listener, transport, 6)
    calls = [e["data"] for e in events if e["kind"].startswith("mcp.")]
    assert len(calls) == 2
    for data in calls:
        assert data["server"] == f"{Path(sys.executable).name} mcp_server.py"
        assert data["tool"] == "echo_words"
    assert calls[1]["result_sha256"] != content_sha256(b"")
    _assert_no_content(transport)


def test_agent_outside_a_crew(
    provider: FakeProvider, make_listener: Any, transport: MemoryTransport
) -> None:
    from crewai import LLM, Agent

    listener = make_listener()
    llm = LLM(model="openai/gpt-fake", base_url=provider.base_url, api_key="test-key-not-real")
    agent = Agent(role="Solo", goal="answer", backstory=BACKSTORY, llm=llm)
    agent.kickoff(PROMPT)
    events = _settle(listener, transport, 2)
    assert {e["agent"]["id"] for e in events} == {"crewai/Solo"}
    _assert_no_content(transport)


def test_unreachable_undenia_does_not_break_the_crew(
    provider: FakeProvider, make_listener: Any
) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # closed once the block ends: nothing listens there
    errors: list[str] = []

    def factory(agent_id: str, agent_name: str) -> Client:
        return Client(
            f"https://127.0.0.1:{port}",
            agent_id=agent_id,
            timeout=0.5,
            max_retries=1,
            flush_interval=0.01,
            on_error=errors.append,
        )

    began = time.monotonic()
    result = _crew(provider).kickoff()
    baseline = time.monotonic() - began

    listener = make_listener(client_factory=factory)
    began = time.monotonic()
    result_with = _crew(provider).kickoff()
    elapsed = time.monotonic() - began
    assert str(result_with) == str(result)
    assert elapsed < baseline + 2.0
    listener.flush(timeout=5.0)
    assert wait_for(lambda: listener.stats.dropped_after_retries > 0, timeout=10.0)
    assert errors


needs_litellm = pytest.mark.skipif(
    importlib.util.find_spec("litellm") is None
    or importlib.util.find_spec("undenia_litellm") is None,
    reason="needs litellm and undenia-litellm (CI installs them in a dedicated step)",
)


@pytest.fixture
def lite_logger() -> Iterator[tuple[Any, MemoryTransport]]:
    from undenia_litellm import UndeniaLogger

    lite_transport = MemoryTransport()

    def lite_factory(agent_id: str, agent_name: str) -> Client:
        return Client(agent_id=agent_id, transport=lite_transport, flush_interval=0.01)

    logger = UndeniaLogger(client_factory=lite_factory)
    yield logger, lite_transport
    logger.close()


@needs_litellm
def test_no_double_recording_with_undenia_litellm(
    provider: FakeProvider,
    make_listener: Any,
    transport: MemoryTransport,
    lite_logger: tuple[Any, MemoryTransport],
) -> None:
    """An ``undenia-litellm`` logger records the model calls; this connector the tool uses.

    CrewAI resets ``litellm.callbacks`` before each call, but keeps
    ``litellm.success_callback`` and ``litellm.failure_callback``.
    """
    import litellm

    logger, lite_transport = lite_logger
    saved = (list(litellm.success_callback), list(litellm.failure_callback))
    litellm.success_callback.append(logger)
    litellm.failure_callback.append(logger)
    try:
        listener = make_listener()
        _crew(provider, is_litellm=True).kickoff()
        events = _settle(listener, transport, 2)
        logger.flush()
        assert wait_for(lambda: len(lite_transport.events) >= 4, timeout=10.0), logger.stats
    finally:
        litellm.success_callback[:], litellm.failure_callback[:] = saved
    assert [e["kind"] for e in events] == ["mcp.call", "mcp.result"]
    assert listener.stats.llm_calls_left_to_litellm == 2
    assert {e["kind"] for e in lite_transport.events} == {"llm.request", "llm.response"}


@needs_litellm
def test_logger_dropped_by_crewai_is_not_relied_on(
    provider: FakeProvider,
    make_listener: Any,
    transport: MemoryTransport,
    lite_logger: tuple[Any, MemoryTransport],
) -> None:
    """CrewAI replaces ``litellm.callbacks`` before each call: a logger set there is dropped.

    The connector checks at each call, so it records the model calls itself.
    """
    import litellm

    logger, lite_transport = lite_logger
    saved = list(litellm.callbacks)
    litellm.callbacks = [*saved, logger]
    try:
        listener = make_listener()
        _crew(provider, is_litellm=True).kickoff()
        events = _settle(listener, transport, 6)
    finally:
        litellm.callbacks = saved
    assert [e["kind"] for e in events].count("llm.request") == 2
    assert listener.stats.llm_calls_left_to_litellm == 0
    assert lite_transport.events == []
