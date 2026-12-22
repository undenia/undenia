# SPDX-License-Identifier: Apache-2.0
"""Listener behaviour: identity, MCP tools, failure isolation, configuration."""

from __future__ import annotations

import sys
import time
import types
from types import SimpleNamespace
from typing import Any

import pytest
from undenia.client import Client, TransportError

from crewai_undenia import listener_from_env, undenia_litellm_active
from crewai_undenia._listener import UndeniaListener

from .conftest import MemoryTransport, load_fixture, replay, wait_for

NOW = "2026-12-22T10:00:00+00:00"


def _llm_start(call_id: str = "c1", **extra: Any) -> dict[str, Any]:
    return {
        "call_id": call_id,
        "event_id": f"ev-{call_id}",
        "model": "m",
        "messages": "hi",
        "agent_role": "Writer",
        "agent_id": "a-1",
        "task_id": "t-1",
        "timestamp": NOW,
        **extra,
    }


def _llm_end(call_id: str = "c1", **extra: Any) -> dict[str, Any]:
    return {
        "call_id": call_id,
        "model": "m",
        "response": "ok",
        "agent_role": "Writer",
        "agent_id": "a-1",
        "task_id": "t-1",
        "timestamp": NOW,
        **extra,
    }


SOURCE = {"provider": "openai", "base_url": "http://127.0.0.1:1/v1", "is_litellm": False}


def test_rejects_bad_configuration(make_listener: Any) -> None:
    with pytest.raises(ValueError, match="default_agent_id"):
        make_listener(default_agent_id=" ")
    with pytest.raises(ValueError, match="llm_events"):
        make_listener(llm_events="sometimes")
    with pytest.raises(ValueError, match="max_clients"):
        make_listener(max_clients=0)


def test_from_env(make_listener: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from crewai.events import crewai_event_bus

    with crewai_event_bus.scoped_handlers():
        listener = listener_from_env(
            {
                "UNDENIA_ENDPOINT": "https://127.0.0.1:1",
                "UNDENIA_TOKEN": "t",
                "UNDENIA_CREWAI_DEFAULT_AGENT": "billing",
                "UNDENIA_CREWAI_LLM_EVENTS": " Never ",
            }
        )
        assert listener._default_agent_id == "billing"
        assert listener._llm_mode == "never"
        assert listener._endpoint == "https://127.0.0.1:1"
        listener.disable()
        monkeypatch.delenv("UNDENIA_CREWAI_LLM_EVENTS", raising=False)
        default = listener_from_env()
        assert default._llm_mode == "auto"
        assert default._default_agent_id == "crewai"
        default.disable()


def test_import_registers_listener(monkeypatch: pytest.MonkeyPatch) -> None:
    from crewai.events import crewai_event_bus

    monkeypatch.setenv("UNDENIA_ENDPOINT", "https://127.0.0.1:1")
    sys.modules.pop("crewai_undenia.listener", None)
    with crewai_event_bus.scoped_handlers():
        import crewai_undenia.listener as module

        assert isinstance(module.listener, UndeniaListener)
        module.listener.disable()
    sys.modules.pop("crewai_undenia.listener", None)


def test_default_factory_uses_endpoint(make_listener: Any) -> None:
    listener = make_listener(
        client_factory=None,
        endpoint="https://127.0.0.1:9",
        token="test-token",  # noqa: S106, flush_interval=0.05
    )
    client = listener._client("crew/Role", "Role")
    assert isinstance(client, Client)
    assert client.agent == {"id": "crew/Role", "name": "Role"}
    assert listener._client("crew/Role", "Role") is client


def test_connector_failure_never_reaches_crewai(make_listener: Any) -> None:
    errors: list[str] = []

    def broken_factory(agent_id: str, agent_name: str) -> Client:
        raise RuntimeError("cannot build a client")

    listener = make_listener(client_factory=broken_factory, on_error=errors.append)
    listener._on_llm_started(SOURCE, _llm_start())
    listener._on_llm_completed(SOURCE, _llm_end())  # must not raise
    assert listener.stats.errors == 1
    assert errors == ["crewai-undenia: RuntimeError"]
    assert listener.stats.last_error == "crewai-undenia: RuntimeError"


def test_broken_on_error_is_ignored(make_listener: Any) -> None:
    def on_error(message: str) -> None:
        raise ValueError("broken callback")

    def broken_factory(agent_id: str, agent_name: str) -> Client:
        raise RuntimeError

    listener = make_listener(client_factory=broken_factory, on_error=on_error)
    listener._on_tool_started({}, {"event_id": "e", "tool_name": "t", "tool_args": {}})
    listener._on_tool_finished({}, {"started_event_id": "e", "tool_name": "t", "output": "x"})
    assert listener.stats.errors == 1


def test_slow_undenia_does_not_slow_handlers(make_listener: Any) -> None:
    class SlowTransport:
        def send(self, batch: list[bytes]) -> None:
            time.sleep(1.0)

    def factory(agent_id: str, agent_name: str) -> Client:
        return Client(agent_id=agent_id, transport=SlowTransport(), flush_interval=0.01)

    listener = make_listener(client_factory=factory)
    began = time.monotonic()
    for i in range(50):
        listener._on_llm_started(SOURCE, _llm_start(f"c{i}"))
        listener._on_llm_completed(SOURCE, _llm_end(f"c{i}"))
    assert time.monotonic() - began < 0.5
    assert listener.stats.llm_calls_recorded == 50
    listener.disable()


def test_dropped_events_are_chained_later(make_listener: Any, transport: MemoryTransport) -> None:
    class Refusing:
        def send(self, batch: list[bytes]) -> None:
            raise TransportError("refused", retryable=False)

    def factory(agent_id: str, agent_name: str) -> Client:
        chosen = Refusing() if agent_id.endswith("/Lost") else transport
        return Client(agent_id=agent_id, transport=chosen, flush_interval=0.01, max_retries=0)

    listener = make_listener(client_factory=factory)
    listener._on_llm_started(SOURCE, _llm_start("x", agent_role="Lost"))
    listener._on_llm_completed(SOURCE, _llm_end("x", agent_role="Lost"))
    assert wait_for(lambda: listener.stats.dropped_after_retries == 2)
    listener._on_llm_started(SOURCE, _llm_start("y"))
    listener._on_llm_completed(SOURCE, _llm_end("y"))
    listener.flush()
    assert wait_for(lambda: len(transport.events) == 2)
    assert all(e["data"]["connector_dropped"] == 2 for e in transport.events)
    assert "refused" in (listener.stats.last_error or "")


def test_client_eviction_keeps_counters(make_listener: Any, transport: MemoryTransport) -> None:
    listener = make_listener(max_clients=1)
    for role in ("A", "B", "C"):
        listener._on_llm_started(SOURCE, _llm_start(role, agent_role=role))
        listener._on_llm_completed(SOURCE, _llm_end(role, agent_role=role))
    assert wait_for(lambda: listener.stats.sent == 6)
    assert listener.stats.clients == 1
    assert {e["agent"]["id"] for e in transport.events} == {"crewai/A", "crewai/B", "crewai/C"}


def test_disable_and_enable(make_listener: Any, transport: MemoryTransport) -> None:
    listener = make_listener()
    listener.disable()
    listener._on_llm_started(SOURCE, _llm_start("a"))
    listener._on_llm_completed(SOURCE, _llm_end("a"))
    listener.enable()
    listener._on_llm_started(SOURCE, _llm_start("b"))
    listener._on_llm_completed(SOURCE, _llm_end("b"))
    listener.flush()
    assert wait_for(lambda: len(transport.events) == 2)
    assert {e["data"]["request_id"] for e in transport.events} == {"b"}


def test_close_declares_unfinished_calls(make_listener: Any, transport: MemoryTransport) -> None:
    listener = make_listener()
    listener._on_llm_started(SOURCE, _llm_start("hung"))
    listener._on_tool_finished(
        {},
        {
            "started_event_id": "never-started",
            "tool_name": "t",
            "output": "x",
            "agent_role": "Writer",
        },
    )
    assert listener.stats.pending == 2
    assert listener.close() is True
    events = transport.events
    assert [e["kind"] for e in events] == ["llm.request", "llm.response", "mcp.call", "mcp.result"]
    assert events[1]["data"]["unfinished"] is True
    assert events[2]["data"]["call_missing"] is True
    assert listener.stats.incomplete_pairs == 2
    assert listener.stats.clients == 0


def test_ends_without_any_id_are_declared_at_once(
    make_listener: Any, transport: MemoryTransport
) -> None:
    listener = make_listener()
    listener._on_llm_failed(SOURCE, {"error": "boom", "model": "m", "agent_role": "Writer"})
    listener._on_tool_error(
        {}, {"tool_name": "t", "error": "KeyError('x')", "agent_role": "Writer"}
    )
    listener.flush()
    assert wait_for(lambda: len(transport.events) == 4)
    assert transport.events[1]["data"]["error"] == "Error"
    assert transport.events[3]["data"]["error"] == "KeyError"


def test_flush_survives_a_broken_bus(make_listener: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from crewai.events import crewai_event_bus

    listener = make_listener()

    def broken(timeout: float | None = None) -> bool:
        raise RuntimeError

    monkeypatch.setattr(crewai_event_bus, "flush", broken)
    assert listener.flush(timeout=0.1) is False
    assert listener.stats.errors == 1
    assert listener.close(timeout=0.1) is True


def test_identity_from_crew_manager_and_agent_object(
    make_listener: Any, transport: MemoryTransport
) -> None:
    listener = make_listener()
    crew = SimpleNamespace(
        name="sales",
        agents=[SimpleNamespace(id="a-1", role="Writer", tools=None)],
        manager_agent=SimpleNamespace(id="m-1", role="Manager", tools=[]),
        tasks=[SimpleNamespace(id="t-1", name="draft"), SimpleNamespace(id="t-2", name=None)],
    )
    listener._on_crew_started(crew, {"crew_name": None})
    listener._on_llm_started(SOURCE, _llm_start("w"))
    listener._on_llm_completed(SOURCE, _llm_end("w"))
    listener._on_llm_started(
        SOURCE, _llm_start("m", agent_id="m-1", agent_role="Manager", task_id="t-2")
    )
    listener._on_llm_completed(SOURCE, _llm_end("m", agent_id="m-1", agent_role="Manager"))
    # An event that carries the agent object (CrewAI's ToolUsage path).
    other_crew = SimpleNamespace(name="ops")
    agent = SimpleNamespace(id="z-9", role="Runner", crew=other_crew)
    listener._on_tool_started(
        {}, {"event_id": "e1", "tool_name": "t", "tool_args": {}, "agent": agent}
    )
    listener._on_tool_finished({}, {"started_event_id": "e1", "tool_name": "t", "output": "o"})
    listener.flush()
    assert wait_for(lambda: len(transport.events) == 6)
    # One client per agent: the order between agents is not fixed.
    by_agent = {e["agent"]["id"]: e["data"] for e in transport.events}
    assert set(by_agent) == {"sales/Writer", "sales/Manager", "ops/Runner"}
    assert by_agent["sales/Writer"]["task"] == "draft"
    assert "task" not in by_agent["sales/Manager"]
    assert by_agent["ops/Runner"]["crewai_agent_id"] == "z-9"


class _McpTool:
    def __init__(self, server: str, name: str) -> None:
        self.server_name = server
        self.original_tool_name = name
        self.name = f"{server}_{name}"


class _Structured:
    def __init__(self, original: Any) -> None:
        self.name = original.name
        self._original_tool = original


def test_mcp_tools_found_on_the_executor(make_listener: Any, transport: MemoryTransport) -> None:
    listener = make_listener()
    mcp = _McpTool("https://mcp.example.com/sse?key=SECRET", "search")
    executor = SimpleNamespace(tools=[_Structured(mcp)], original_tools=None)
    reported = "https_mcp_example_com_sse_key_secret_search"  # CrewAI's sanitized name
    listener._on_tool_started(
        executor, {"event_id": "e1", "tool_name": reported, "tool_args": {"q": 1}}
    )
    listener._on_tool_finished(
        executor, {"started_event_id": "e1", "tool_name": reported, "output": "r"}
    )
    listener.flush()
    assert wait_for(lambda: len(transport.events) == 2)
    for e in transport.events:
        assert (e["data"]["server"], e["data"]["tool"]) == ("mcp.example.com", "search")
    assert "SECRET" not in transport.raw


def test_mcp_tools_found_from_crew_and_mcp_events(
    make_listener: Any, transport: MemoryTransport
) -> None:
    listener = make_listener()
    crew = SimpleNamespace(
        name="c",
        agents=[SimpleNamespace(id="a", role="R", tools=[_McpTool("notes", "list")])],
        tasks=[],
        manager_agent=None,
    )
    listener._on_crew_started(crew, {})
    listener._on_mcp_started(
        None, {"server_name": "/usr/bin/node /srv/files.js", "tool_name": "read"}
    )
    listener._on_mcp_started(None, {"server_name": None, "tool_name": "read"})
    odd_executor = SimpleNamespace(tools=42)  # not iterable: ignored
    listener._on_tool_started(
        odd_executor, {"event_id": "e1", "tool_name": "notes_list", "tool_args": {}}
    )
    listener._on_tool_finished(
        odd_executor, {"started_event_id": "e1", "tool_name": "notes_list", "output": "x"}
    )
    listener._on_tool_started(
        {}, {"event_id": "e2", "tool_name": "/usr/bin/node /srv/files.js_read", "tool_args": {}}
    )
    listener._on_tool_finished({}, {"started_event_id": "e2", "output": "x"})
    listener.flush()
    assert wait_for(lambda: len(transport.events) == 4)
    servers = [(e["data"]["server"], e["data"]["tool"]) for e in transport.events]
    assert servers == [("notes", "list")] * 2 + [("node files.js", "read")] * 2


def test_undenia_litellm_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(sys.modules, "litellm", raising=False)
    assert undenia_litellm_active() is False
    module = types.ModuleType("litellm")
    module.callbacks = 7  # type: ignore[attr-defined]  # not a list: ignored
    module.success_callback = ["langfuse", object()]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "litellm", module)
    assert undenia_litellm_active() is False
    module.failure_callback = ["undenia_litellm.proxy_handler_instance"]  # type: ignore[attr-defined]
    assert undenia_litellm_active() is True


def test_replayed_events_after_close_reopen_clients(
    make_listener: Any, transport: MemoryTransport
) -> None:
    listener = make_listener()
    records = load_fixture("crewai-1.15.54-ok.json")
    replay(listener, records)
    listener.close()
    replay(listener, records)  # same ids: already declared, skipped
    listener.flush()
    assert len(transport.events) == 6
    assert listener.stats.duplicates_skipped == 6
