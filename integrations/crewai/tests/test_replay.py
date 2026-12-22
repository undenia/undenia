# SPDX-License-Identifier: Apache-2.0
"""The listener on events recorded from real CrewAI runs (lowest and latest supported versions)."""

from __future__ import annotations

import sys
import types
from collections.abc import Iterator
from typing import Any

import pytest
from undenia.client import content_sha256

from crewai_undenia._mapping import to_jsonable as _to_jsonable

from .conftest import MemoryTransport, fixture_names, load_fixture, replay, wait_for

MARKS = (
    "PROMPT-MARK",
    "ANSWER-MARK",
    "TOOL-ARG-MARK",
    "TOOL-RESULT-MARK",
    "TOOL-ERROR-MARK",
    "bad request",
    "backstory",
    "count the words",
    "test-key-not-real",
)


def _settle(listener: Any, transport: MemoryTransport, count: int) -> list[dict[str, Any]]:
    listener.flush(timeout=5.0)
    assert wait_for(lambda: len(transport.events) >= count)
    return transport.events


def _by_class(records: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [r for r in records if r["class"] == name]


@pytest.fixture
def fake_litellm() -> Iterator[types.ModuleType]:
    """A ``litellm`` module whose callbacks hold an ``undenia-litellm`` logger."""
    logger_cls = type("UndeniaLogger", (), {"__module__": "undenia_litellm._logger"})
    module = types.ModuleType("litellm")
    module.callbacks = [logger_cls()]  # type: ignore[attr-defined]
    saved = sys.modules.get("litellm")
    sys.modules["litellm"] = module
    yield module
    if saved is None:
        del sys.modules["litellm"]
    else:
        sys.modules["litellm"] = saved


def test_reexport_is_lazy() -> None:
    import crewai_undenia

    with pytest.raises(AttributeError):
        _ = crewai_undenia.nothing_here
    assert crewai_undenia.UndeniaListener.__name__ == "UndeniaListener"


@pytest.mark.parametrize(
    "name", [n for n in fixture_names() if n.endswith(("-ok.json", "-stream.json"))]
)
def test_successful_crew(name: str, make_listener: Any, transport: MemoryTransport) -> None:
    records = load_fixture(name)
    listener = make_listener()
    replay(listener, records)
    events = _settle(listener, transport, 6)

    assert [e["kind"] for e in events] == [
        "llm.request",
        "llm.response",
        "mcp.call",
        "mcp.result",
        "llm.request",
        "llm.response",
    ]
    for e in events:
        assert e["type"] == "declared"
        assert e["agent"] == {"id": "audit-crew/Researcher", "name": "Researcher"}
        assert e["data"]["task"] == "count-task"
        assert e["data"]["via"]["name"] == "crewai"
        assert "source" not in e["data"]
        assert "declared_agent_id" not in e["data"]

    starts = _by_class(records, "LLMCallStartedEvent")
    ends = _by_class(records, "LLMCallCompletedEvent")
    request, response = events[0]["data"], events[1]["data"]
    assert request["request_id"] == response["request_id"] == starts[0]["event"]["call_id"]
    assert request["provider"] == "openai"
    assert request["model"] == "gpt-fake"
    assert request["api_host"].startswith("127.0.0.1:")
    assert request["body_sha256"] == content_sha256(_to_jsonable(starts[0]["event"]["messages"]))
    assert request["tools_sha256"] == content_sha256(_to_jsonable(starts[0]["event"]["tools"]))
    assert response["body_sha256"] == content_sha256(_to_jsonable(ends[0]["event"]["response"]))
    assert response["call_type"] == "tool_call"
    assert events[5]["data"]["call_type"] == "llm_call"
    assert request["started_at"] < response["ended_at"]
    if ends[0]["event"].get("usage"):
        assert (response["tokens_in"], response["tokens_out"]) == (11, 7)
        assert (request["tokens_in"], request["tokens_out"]) == (11, 0)
    else:  # CrewAI before 1.13 does not report usage in its events
        assert (response["tokens_in"], response["tokens_out"]) == (0, 0)

    call, result = events[2]["data"], events[3]["data"]
    tool_start = _by_class(records, "ToolUsageStartedEvent")[0]["event"]
    assert call["server"] == result["server"] == "crewai:local"
    assert call["tool"] == result["tool"] == "word_count"
    assert call["call_id"] == result["call_id"] == tool_start["event_id"]
    # CrewAI gives the arguments as a JSON string at start and a dict at the end.
    assert call["args_sha256"] == result["args_sha256"]
    assert call["args_sha256"] == content_sha256({"text": "TOOL-ARG-MARK-2207 count these words"})
    assert result["result_sha256"] == content_sha256("TOOL-RESULT-MARK 4 words")
    assert result["from_cache"] is False
    assert "error" not in result

    raw = transport.raw
    for mark in MARKS:
        assert mark not in raw
    stats = listener.stats
    assert (stats.llm_calls_recorded, stats.tool_calls_recorded) == (2, 1)
    assert stats.incomplete_pairs == stats.errors == 0


@pytest.mark.parametrize("name", [n for n in fixture_names() if n.endswith("-ok.json")])
def test_out_of_order_handlers(name: str, make_listener: Any, transport: MemoryTransport) -> None:
    """CrewAI runs handlers in a thread pool: an end can be handled before its start."""
    records = load_fixture(name)
    listener = make_listener()
    replay(listener, records[:1] + list(reversed(records[1:])))
    events = _settle(listener, transport, 6)
    kinds = [e["kind"] for e in events]
    assert kinds.count("llm.request") == kinds.count("llm.response") == 2
    for i in range(0, 6, 2):  # each pair is declared together, start first
        assert events[i]["kind"].endswith((".request", ".call"))
        assert events[i]["data"].get("request_id", events[i]["data"].get("call_id")) == events[
            i + 1
        ]["data"].get("request_id", events[i + 1]["data"].get("call_id"))
    assert listener.stats.incomplete_pairs == 0


@pytest.mark.parametrize("name", [n for n in fixture_names() if n.endswith("-llm-failure.json")])
def test_failed_model_call(name: str, make_listener: Any, transport: MemoryTransport) -> None:
    records = load_fixture(name)
    listener = make_listener()
    replay(listener, records)
    events = _settle(listener, transport, 6)
    # CrewAI emits LLMCallFailedEvent twice per failed call: recorded once.
    assert len(_by_class(records, "LLMCallFailedEvent")) == 6
    assert [e["kind"] for e in events] == ["llm.request", "llm.response"] * 3
    assert listener.stats.duplicates_skipped == 3
    for response in (e["data"] for e in events if e["kind"] == "llm.response"):
        assert response["error"] == "Error"
        assert response["error_code"] == "400"
        assert response["body_sha256"] == content_sha256(b"")
        assert response["tokens_out"] == 0
        assert len(response["error_sha256"]) == 43
    for mark in MARKS:
        assert mark not in transport.raw


@pytest.mark.parametrize("name", [n for n in fixture_names() if n.endswith("-tool-failure.json")])
def test_failed_tool(name: str, make_listener: Any, transport: MemoryTransport) -> None:
    listener = make_listener()
    replay(listener, load_fixture(name))
    events = _settle(listener, transport, 6)
    result = next(e["data"] for e in events if e["kind"] == "mcp.result")
    assert result["tool"] == "broken_tool"
    assert result["error"] == "RuntimeError"
    assert result["result_missing"] is True
    assert result["result_sha256"] == content_sha256(b"")
    for mark in MARKS:
        assert mark not in transport.raw


def test_litellm_route_left_to_undenia_litellm(
    make_listener: Any, transport: MemoryTransport, fake_litellm: types.ModuleType
) -> None:
    records = load_fixture("crewai-1.15.54-litellm.json")
    listener = make_listener()
    replay(listener, records)
    events = _settle(listener, transport, 2)
    assert [e["kind"] for e in events] == ["mcp.call", "mcp.result"]
    assert listener.stats.llm_calls_left_to_litellm == 2


def test_litellm_route_recorded_without_undenia_litellm(
    make_listener: Any, transport: MemoryTransport, fake_litellm: types.ModuleType
) -> None:
    fake_litellm.callbacks = []  # type: ignore[attr-defined]
    listener = make_listener()
    replay(listener, load_fixture("crewai-1.15.54-litellm.json"))
    events = _settle(listener, transport, 6)
    request = events[0]["data"]
    assert request["model"] == "openai/gpt-fake"
    assert request["provider"] == "openai"
    assert listener.stats.llm_calls_left_to_litellm == 0


def test_litellm_route_always(
    make_listener: Any, transport: MemoryTransport, fake_litellm: types.ModuleType
) -> None:
    listener = make_listener(llm_events="always")
    replay(listener, load_fixture("crewai-1.15.54-litellm.json"))
    assert len(_settle(listener, transport, 6)) == 6


def test_never_records_tools_only(make_listener: Any, transport: MemoryTransport) -> None:
    listener = make_listener(llm_events="never")
    replay(listener, load_fixture("crewai-1.15.54-ok.json"))
    events = _settle(listener, transport, 2)
    assert [e["kind"] for e in events] == ["mcp.call", "mcp.result"]


def test_unknown_crew_uses_default_prefix(make_listener: Any, transport: MemoryTransport) -> None:
    records = [
        r for r in load_fixture("crewai-1.15.54-ok.json") if r["class"] != "CrewKickoffStartedEvent"
    ]
    listener = make_listener(default_agent_id="my-app")
    replay(listener, records)
    events = _settle(listener, transport, 6)
    assert {e["agent"]["id"] for e in events} == {"my-app/Researcher"}
    assert all("task" not in e["data"] for e in events)  # the task name is known only from the crew
