# SPDX-License-Identifier: Apache-2.0
"""The plugin's behaviour: delivery, identity, failure isolation and strict mode."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import pytest
from undenia.client import Client, TransportError

from google_adk_undenia import (
    STRICT_REFUSAL_CODE,
    STRICT_TOOL_REFUSAL,
    UndeniaPlugin,
)
from google_adk_undenia._plugin import _Bounded, parse_strict

from .conftest import MemoryTransport
from .recorded import RecordedContext, recorded_tool, records, replay


def ctx(agent: str = "agent_a", invocation: str = "e-1", call_id: str | None = None) -> Any:
    out = RecordedContext(
        agent_name=agent,
        invocation_id=invocation,
        _invocation_context={"app_name": "app", "session": {"id": "s"}, "user_id": "u"},
    )
    if call_id:
        out["function_call_id"] = call_id
    return out


TOOL = recorded_tool({"name": "lookup", "class": "FunctionTool"})
REQUEST = {"model": "gemini-2.5-flash", "contents": [{"role": "user", "parts": [{"text": "q"}]}]}
RESPONSE = {"content": {"role": "model", "parts": [{"text": "a"}]}}


class FailingTransport:
    def __init__(self) -> None:
        self.calls = 0

    def send(self, batch: list[bytes]) -> None:
        self.calls += 1
        raise TransportError("down", retryable=False)


class HangingTransport:
    def __init__(self) -> None:
        self.release = threading.Event()

    def send(self, batch: list[bytes]) -> None:
        self.release.wait(5)
        raise TransportError("timeout", retryable=False)


def make_plugin(transport: Any, **kw: Any) -> UndeniaPlugin:
    def factory(agent_id: str, agent_name: str) -> Client:
        return Client(
            agent_id=agent_id,
            agent_name=agent_name,
            transport=transport,
            flush_interval=0.01,
            max_retries=0,
        )

    return UndeniaPlugin(client_factory=factory, environ={}, **kw)


async def model_turn(plugin: UndeniaPlugin, c: Any) -> Any:
    out = await plugin.before_model_callback(callback_context=c, llm_request=REQUEST)
    await plugin.after_model_callback(callback_context=c, llm_response=RESPONSE)
    return out


async def tool_turn(plugin: UndeniaPlugin, c: Any, result: Any = None) -> Any:
    out = await plugin.before_tool_callback(tool=TOOL, tool_args={"q": 1}, tool_context=c)
    await plugin.after_tool_callback(
        tool=TOOL, tool_args={"q": 1}, tool_context=c, result=out if out else (result or {"r": 2})
    )
    return out


# -- identity --------------------------------------------------------------------


async def test_one_agent_per_adk_agent(plugin: UndeniaPlugin, transport: MemoryTransport) -> None:
    await model_turn(plugin, ctx("agent_a"))
    await model_turn(plugin, ctx("agent_b"))
    assert plugin.flush(2)
    ids = sorted(e["agent"]["id"] for e in transport.events)
    assert ids == ["app/agent_a"] * 2 + ["app/agent_b"] * 2
    assert plugin.stats.clients == 2


async def test_agent_id_override_and_format(factory: Any, transport: MemoryTransport) -> None:
    plug = UndeniaPlugin(client_factory=factory, agent_id="billing", environ={})
    await model_turn(plug, ctx())
    plug2 = UndeniaPlugin(
        client_factory=factory, environ={"UNDENIA_GOOGLE_ADK_AGENT_FORMAT": "{agent}"}
    )
    await model_turn(plug2, ctx())
    assert plug.flush(2) and plug2.flush(2)
    ids = {e["agent"]["id"] for e in transport.events}
    assert ids == {"billing", "agent_a"}
    plug.shutdown(1)
    plug2.shutdown(1)


async def test_client_eviction(factory: Any, transport: MemoryTransport) -> None:
    plug = UndeniaPlugin(client_factory=factory, max_clients=1, environ={})
    await model_turn(plug, ctx("a1"))
    await model_turn(plug, ctx("a2"))
    deadline = time.monotonic() + 3
    while plug.stats.sent < 4 and time.monotonic() < deadline:
        await asyncio.sleep(0.02)
    assert plug.stats.clients == 1
    assert plug.stats.sent == 4
    plug.shutdown(1)


# -- pairing ---------------------------------------------------------------------


async def test_parallel_agents_pair_separately(
    plugin: UndeniaPlugin, transport: MemoryTransport
) -> None:
    a, b = ctx("a"), ctx("b")
    await plugin.before_model_callback(callback_context=a, llm_request=REQUEST)
    await plugin.before_model_callback(callback_context=b, llm_request=REQUEST)
    await plugin.after_model_callback(callback_context=b, llm_response=RESPONSE)
    await plugin.after_model_callback(callback_context=a, llm_response=RESPONSE)
    assert plugin.flush(2)
    by_agent: dict[str, list[str]] = {}
    for e in transport.events:
        by_agent.setdefault(e["data"]["adk_agent"], []).append(e["data"]["request_id"])
    assert all(len(set(ids)) == 1 for ids in by_agent.values())
    assert by_agent["a"] != by_agent["b"]


async def test_unmatched_callbacks_are_marked(
    plugin: UndeniaPlugin, transport: MemoryTransport
) -> None:
    await plugin.after_model_callback(
        callback_context=ctx(), llm_response={**RESPONSE, "model_version": "gemini-x"}
    )
    await plugin.on_model_error_callback(
        callback_context=ctx(), llm_request=REQUEST, error=RuntimeError("x")
    )
    await plugin.after_tool_callback(
        tool=TOOL, tool_args={"q": 1}, tool_context=ctx(call_id="c9"), result={"r": 1}
    )
    await plugin.on_tool_error_callback(
        tool=TOOL, tool_args={"q": 2}, tool_context=ctx(call_id="c8"), error=ValueError("x")
    )
    assert plugin.flush(2)
    events = [e["data"] for e in transport.events]
    assert events[0]["request_missing"] and events[0]["model"] == "gemini-x"
    assert events[1]["request_missing"] and events[1]["model"] == "gemini-2.5-flash"
    assert events[2]["call_missing"] and "duration_ms" not in events[2]
    assert events[3]["call_missing"]
    assert plugin.stats.unmatched == 4


async def test_recovered_tool_error_recorded_once(
    plugin: UndeniaPlugin, transport: MemoryTransport
) -> None:
    c = ctx(call_id="c1")
    await plugin.before_tool_callback(tool=TOOL, tool_args={"q": 1}, tool_context=c)
    await plugin.on_tool_error_callback(
        tool=TOOL, tool_args={"q": 1}, tool_context=c, error=RuntimeError("boom")
    )
    # Another plugin recovered the error: ADK then runs the after-tool callbacks.
    await plugin.after_tool_callback(
        tool=TOOL, tool_args={"q": 1}, tool_context=c, result={"recovered": True}
    )
    assert plugin.flush(2)
    assert [e["kind"] for e in transport.events] == ["mcp.call", "mcp.result"]
    assert transport.events[1]["data"]["status"] == "error"


async def test_cancelled_tool(plugin: UndeniaPlugin, transport: MemoryTransport) -> None:
    c = ctx(call_id="c1")
    await plugin.before_tool_callback(tool=TOOL, tool_args={}, tool_context=c)
    await plugin.on_tool_error_callback(
        tool=TOOL, tool_args={}, tool_context=c, error=asyncio.CancelledError()
    )
    assert plugin.flush(2)
    result = transport.events[1]["data"]
    assert result["status"] == "cancelled"
    assert result["cancelled"] is True


async def test_tool_without_call_id(plugin: UndeniaPlugin, transport: MemoryTransport) -> None:
    await tool_turn(plugin, ctx())
    assert plugin.flush(2)
    call, result = (e["data"] for e in transport.events)
    assert call["call_id"] == result["call_id"]
    assert call["call_id"].startswith("e-1:lookup:")
    assert plugin.stats.unmatched == 0


async def test_streamed_chunks_counted(plugin: UndeniaPlugin, transport: MemoryTransport) -> None:
    c = ctx()
    await plugin.before_model_callback(callback_context=c, llm_request=REQUEST)
    for _ in range(3):
        await plugin.after_model_callback(callback_context=c, llm_response={"partial": True})
    await plugin.on_model_error_callback(
        callback_context=c, llm_request=REQUEST, error=asyncio.CancelledError()
    )
    assert plugin.flush(2)
    response = transport.events[1]["data"]
    assert response["chunks"] == 3
    assert response["cancelled"] is True


# -- failure isolation ---------------------------------------------------------------


async def test_undenia_down_never_breaks_the_agent() -> None:
    transport = FailingTransport()
    plug = make_plugin(transport)
    assert await model_turn(plug, ctx()) is None
    assert await tool_turn(plug, ctx(call_id="c1")) is None
    plug.flush(2)
    stats = plug.stats
    assert stats.dropped_after_retries >= 1
    assert stats.errors == 0  # delivery failures are counted by the clients
    # The loss is chained into the next events.
    good = MemoryTransport()
    plug.shutdown(1)  # keeps the counters; next events go to a working transport
    plug._factory = lambda a, n: Client(
        agent_id=a, agent_name=n, transport=good, flush_interval=0.01
    )
    await model_turn(plug, ctx())
    plug.flush(2)
    assert good.events[0]["data"]["connector_dropped"] >= 1
    plug.shutdown(1)


async def test_hanging_transport_does_not_slow_callbacks() -> None:
    transport = HangingTransport()
    plug = make_plugin(transport)
    start = time.monotonic()
    for i in range(50):
        await model_turn(plug, ctx(invocation=f"e-{i}"))
        await tool_turn(plug, ctx(call_id=f"c{i}"))
    assert time.monotonic() - start < 1.0
    transport.release.set()
    plug.shutdown(1)


async def test_connector_errors_are_contained() -> None:
    errors: list[str] = []

    def broken_factory(agent_id: str, agent_name: str) -> Client:
        raise RuntimeError("factory broke")

    def broken_on_error(message: str) -> None:
        errors.append(message)
        raise RuntimeError("on_error broke too")

    plug = UndeniaPlugin(client_factory=broken_factory, on_error=broken_on_error, environ={})
    assert await model_turn(plug, ctx()) is None
    assert await tool_turn(plug, ctx(call_id="c1")) is None
    await plug.on_model_error_callback(
        callback_context=ctx(), llm_request=REQUEST, error=RuntimeError()
    )
    await plug.on_tool_error_callback(
        tool=TOOL, tool_args={}, tool_context=ctx(call_id="c2"), error=RuntimeError()
    )
    assert plug.stats.errors >= 4
    assert all(m == "google-adk-undenia: RuntimeError" for m in errors)


class Exploding:
    """An argument whose every attribute access fails."""

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError("boom")

    def __iter__(self) -> Any:
        raise RuntimeError("boom")


async def test_odd_arguments_are_contained(plugin: UndeniaPlugin) -> None:
    class BadArgs(dict[str, Any]):
        def items(self) -> Any:
            raise RuntimeError("no items")

    assert (
        await plugin.before_model_callback(callback_context=ctx(), llm_request=Exploding()) is None
    )
    assert (
        await plugin.after_model_callback(callback_context=ctx(), llm_response=Exploding()) is None
    )
    assert (
        await plugin.before_tool_callback(tool=TOOL, tool_args=BadArgs(), tool_context=ctx())
        is None
    )
    assert (
        await plugin.after_tool_callback(
            tool=TOOL, tool_args=BadArgs(), tool_context=ctx(), result={}
        )
        is None
    )
    assert (
        await plugin.on_tool_error_callback(
            tool=TOOL, tool_args=BadArgs(), tool_context=ctx(), error=RuntimeError()
        )
        is None
    )
    assert (
        await plugin.on_model_error_callback(
            callback_context=Exploding(), llm_request=REQUEST, error=RuntimeError()
        )
        is None
    )
    assert plugin.stats.errors >= 3


# -- strict mode ---------------------------------------------------------------------


async def test_strict_accepted(transport: MemoryTransport) -> None:
    plug = make_plugin(transport, strict=True)
    assert await model_turn(plug, ctx()) is None
    assert await tool_turn(plug, ctx(call_id="c1")) is None
    plug.flush(2)
    events = transport.events
    assert events[0]["data"]["declared_before_call"] is True
    assert [e["kind"] for e in events].count("mcp.call") == 1
    call = next(e for e in events if e["kind"] == "mcp.call")
    assert call["data"]["declared_before_call"] is True
    assert plug.stats.strict_declared == 2
    plug.shutdown(1)


async def test_strict_refuses_tool_when_undenia_is_down() -> None:
    transport = FailingTransport()
    plug = make_plugin(transport, strict="tools")
    out = await tool_turn(plug, ctx(call_id="c1"))
    assert out == {"error": STRICT_TOOL_REFUSAL}
    # Model calls are not strict in this scope.
    assert await model_turn(plug, ctx()) is None
    assert plug.stats.strict_refused == 1
    plug.shutdown(1)


async def test_strict_refused_events_are_queued() -> None:
    down = FailingTransport()
    plug = make_plugin(down, strict=True)
    good = MemoryTransport()
    plug._send_now = lambda cc, event: False  # type: ignore[method-assign]
    plug._factory = lambda a, n: Client(
        agent_id=a, agent_name=n, transport=good, flush_interval=0.01
    )
    response = await plug.before_model_callback(callback_context=ctx(), llm_request=REQUEST)
    assert response.error_code == STRICT_REFUSAL_CODE
    # ADK may still run after_model for the refusal: it is not recorded twice.
    await plug.after_model_callback(callback_context=ctx(), llm_response=response)
    await plug.on_model_error_callback(
        callback_context=ctx(), llm_request=REQUEST, error=RuntimeError()
    )
    out = await tool_turn(plug, ctx(call_id="c1"))
    assert out == {"error": STRICT_TOOL_REFUSAL}
    plug.flush(2)
    kinds = [(e["kind"], e["data"].get("status")) for e in good.events]
    assert kinds[:2] == [("llm.request", None), ("llm.response", "blocked")]
    assert good.events[0]["data"]["strict_refused"] is True
    assert ("mcp.call", None) in kinds
    result = next(e["data"] for e in good.events if e["kind"] == "mcp.result")
    assert result["status"] == "blocked"
    assert result["error"] == "undenia_not_recorded"
    model_events = [e for e in good.events if e["kind"].startswith("llm.")]
    assert len(model_events) == 3  # request + blocked response, then the unmatched error
    plug.shutdown(1)


async def test_strict_timeout_fails_closed() -> None:
    transport = HangingTransport()
    plug = make_plugin(transport, strict=True, strict_timeout=0.2)
    start = time.monotonic()
    response = await plug.before_model_callback(callback_context=ctx(), llm_request=REQUEST)
    assert time.monotonic() - start < 1.5
    assert response.error_code == STRICT_REFUSAL_CODE
    assert plug.stats.last_error == "google-adk-undenia: strict: TimeoutError"
    transport.release.set()
    plug.shutdown(1)


async def test_strict_connector_error_fails_closed() -> None:
    def broken_factory(agent_id: str, agent_name: str) -> Client:
        raise RuntimeError("factory broke")

    plug = UndeniaPlugin(client_factory=broken_factory, strict=True, environ={})
    assert (await tool_turn(plug, ctx(call_id="c1"))) == {"error": STRICT_TOOL_REFUSAL}
    response = await plug.before_model_callback(callback_context=ctx(), llm_request=REQUEST)
    assert response.error_code == STRICT_REFUSAL_CODE
    # Even a failure before the declaration is built fails closed.
    response = await plug.before_model_callback(callback_context=ctx(), llm_request=Exploding())
    assert response.error_code == STRICT_REFUSAL_CODE

    class BadArgs(dict[str, Any]):
        def items(self) -> Any:
            raise RuntimeError("no items")

    out = await plug.before_tool_callback(tool=TOOL, tool_args=BadArgs(), tool_context=ctx())
    assert out == {"error": STRICT_TOOL_REFUSAL}


async def test_strict_concurrent_calls(transport: MemoryTransport) -> None:
    plug = make_plugin(transport, strict="tools")
    outs = await asyncio.gather(
        *(
            plug.before_tool_callback(
                tool=TOOL, tool_args={"i": i}, tool_context=ctx(call_id=f"c{i}")
            )
            for i in range(20)
        )
    )
    assert outs == [None] * 20
    assert plug.stats.strict_declared == 20
    plug.shutdown(1)


@pytest.mark.parametrize(
    ("value", "scopes"),
    [
        (None, set()),
        (False, set()),
        (True, {"tools", "models"}),
        ("all", {"tools", "models"}),
        ("true", {"tools", "models"}),
        ("tools", {"tools"}),
        ("models", {"models"}),
        ("tools, models", {"tools", "models"}),
        ("off", set()),
        ("", set()),
    ],
)
def test_parse_strict(value: Any, scopes: set[str]) -> None:
    assert parse_strict(value) == scopes


def test_bad_options() -> None:
    with pytest.raises(ValueError, match="unknown strict scope"):
        parse_strict("everything")
    with pytest.raises(TypeError, match="strict must be"):
        parse_strict(1)
    with pytest.raises(ValueError, match="strict_timeout"):
        UndeniaPlugin(strict_timeout=0, environ={})
    with pytest.raises(ValueError, match="must be a number"):
        UndeniaPlugin(environ={"UNDENIA_GOOGLE_ADK_STRICT_TIMEOUT": "soon"})
    with pytest.raises(ValueError, match="default_agent"):
        UndeniaPlugin(default_agent="", environ={})
    with pytest.raises(ValueError, match="max_clients"):
        UndeniaPlugin(max_clients=0, environ={})


def test_environment_configuration() -> None:
    env = {
        "UNDENIA_ENDPOINT": "https://gateway.example:8443",
        "UNDENIA_TOKEN": "gateway-token-for-tests",
        "UNDENIA_GOOGLE_ADK_STRICT": "tools",
        "UNDENIA_GOOGLE_ADK_STRICT_TIMEOUT": "5",
        "UNDENIA_GOOGLE_ADK_AGENT_ID": "fixed",
    }
    plug = UndeniaPlugin(environ=env)
    assert plug.strict == {"tools"}
    assert plug.name == "undenia"
    client = plug._default_factory("fixed", "n")
    assert client.agent == {"id": "fixed", "name": "n"}
    client.close(0.1)


def test_extra_plugins_style_construction(monkeypatch: pytest.MonkeyPatch) -> None:
    """``adk web --extra_plugins`` builds the class with no arguments."""
    monkeypatch.setenv("UNDENIA_GOOGLE_ADK_STRICT", "models")
    assert UndeniaPlugin().strict == {"models"}


async def test_close_flushes(plugin: UndeniaPlugin, transport: MemoryTransport) -> None:
    await model_turn(plugin, ctx())
    await plugin.close()
    assert len(transport.events) == 2
    assert plugin.stats.clients == 0
    assert plugin.stats.sent == 2


async def test_close_contains_errors() -> None:
    errors: list[str] = []
    plug = UndeniaPlugin(environ={}, on_error=errors.append)

    def broken(timeout: float = 5.0) -> bool:
        raise RuntimeError("no")

    plug.shutdown = broken  # type: ignore[method-assign]
    await plug.close()
    assert errors == ["google-adk-undenia: RuntimeError"]


def test_bounded_forgets_oldest() -> None:
    b = _Bounded(limit=2)
    for i in range(3):
        b.put(i, i)
    assert b.get(0) is None and b.get(2) == 2
    assert b.pop(1) == 1


async def test_replay_with_on_error(transport: MemoryTransport, factory: Any) -> None:
    seen: list[str] = []
    plug = UndeniaPlugin(client_factory=factory, on_error=seen.append, environ={})
    await replay(plug, records("2.17.1"))
    assert plug.flush(2)
    assert not seen
    assert plug.stats.errors == 0
    plug.shutdown(1)
