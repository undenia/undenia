# SPDX-License-Identifier: Apache-2.0
"""The plugin: hook registration, delivery, failure isolation and strict mode."""

from __future__ import annotations

import sys
import threading
import time
import types
from collections.abc import Callable
from typing import Any

import pytest
from undenia.client import Client, TransportError

import hermes_undenia
from hermes_undenia import HOOKS, UndeniaPlugin, plugin_from_env
from hermes_undenia._plugin import STRICT_REFUSAL, _registry_toolset

from .conftest import FIXTURE_FILES, MemoryTransport, load_fixture

LATEST = max(FIXTURE_FILES, key=lambda p: [int(x) for x in p.stem.split("-")[1].split(".")])


class FakeCtx:
    def __init__(self, fail_on: str | None = None) -> None:
        self.hooks: dict[str, Callable[..., Any]] = {}
        self.fail_on = fail_on

    def register_hook(self, name: str, callback: Callable[..., Any]) -> None:
        if name == self.fail_on:
            raise RuntimeError("refused")
        self.hooks[name] = callback


@pytest.fixture
def valid_hooks(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """A stand-in for ``hermes_cli.plugins`` with a chosen set of known hooks."""
    hooks: set[str] = set(HOOKS)
    package = types.ModuleType("hermes_cli")
    module = types.ModuleType("hermes_cli.plugins")
    module.VALID_HOOKS = hooks  # type: ignore[attr-defined]
    package.plugins = module  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "hermes_cli", package)
    monkeypatch.setitem(sys.modules, "hermes_cli.plugins", module)
    return hooks


def make(factory: Any, **kwargs: Any) -> UndeniaPlugin:
    kwargs.setdefault("profile", lambda: "coder")
    kwargs.setdefault("toolset_lookup", lambda name: None)
    return UndeniaPlugin(client_factory=factory, **kwargs)


def replay(plugin: UndeniaPlugin, scenario: str) -> list[Any]:
    """Feed the captured hook calls of a scenario to the plugin's hooks."""
    hooks = plugin.hooks()
    out = []
    for call in load_fixture(LATEST)["scenarios"][scenario]:
        callback = hooks.get(call["hook"])
        if callback is not None:
            out.append(callback(**call["kwargs"]))
    return out


def test_register_known_hooks(valid_hooks: set[str], factory: Any) -> None:
    plugin = make(factory)
    ctx = FakeCtx()
    assert plugin.register(ctx) == list(HOOKS)
    valid_hooks.discard("pre_auxiliary_call")
    valid_hooks.discard("post_auxiliary_call")
    valid_hooks.discard("api_request_error")
    ctx = FakeCtx()
    registered = plugin.register(ctx)
    assert "api_request_error" not in registered
    assert (
        set(ctx.hooks)
        == set(registered)
        == {
            "pre_api_request",
            "post_api_request",
            "pre_tool_call",
            "post_tool_call",
        }
    )


def test_register_without_hermes_and_with_refusals(
    monkeypatch: pytest.MonkeyPatch, factory: Any
) -> None:
    monkeypatch.setitem(sys.modules, "hermes_cli.plugins", None)
    errors: list[str] = []
    plugin = make(factory, on_error=errors.append, record_auxiliary=False)
    ctx = FakeCtx(fail_on="post_tool_call")
    registered = plugin.register(ctx)
    assert "post_tool_call" not in registered
    assert "pre_auxiliary_call" not in registered
    assert errors == ["hermes-undenia: register post_tool_call: RuntimeError"]
    assert plugin.stats.errors == 1


def test_module_register_shares_one_plugin(
    valid_hooks: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hermes_undenia, "_instance", None)
    monkeypatch.setenv("UNDENIA_ENDPOINT", "unix:///nonexistent/undenia.sock")
    a, b = FakeCtx(), FakeCtx()
    hermes_undenia.register(a)
    hermes_undenia.register(b)
    assert set(a.hooks) == set(HOOKS)
    plugin = hermes_undenia.get_plugin()
    assert a.hooks["pre_tool_call"].__self__ is plugin  # type: ignore[attr-defined]
    assert b.hooks["pre_tool_call"].__self__ is plugin  # type: ignore[attr-defined]
    plugin.close(timeout=0.1)


def test_scenarios_are_declared(transport: MemoryTransport, factory: Any) -> None:
    plugin = make(factory)
    for scenario in ("model_call", "tool_call", "tool_call_failed", "model_call_failed"):
        assert all(r is None for r in replay(plugin, scenario))
    assert plugin.flush(2.0)
    events = transport.events
    kinds = [e["kind"] for e in events]
    assert kinds.count("llm.request") == 6
    assert kinds.count("llm.response") == 6
    assert kinds.count("mcp.call") == 2 and kinds.count("mcp.result") == 2
    assert all(e["type"] == "declared" for e in events)
    assert all(e["agent"] == {"id": "coder", "name": "Hermes Agent (coder)"} for e in events)
    assert all(e["sdk"]["name"] == "undenia-python" for e in events)
    stats = plugin.stats
    assert (stats.model_calls, stats.model_errors) == (5, 1)
    assert (stats.tool_calls, stats.tool_results) == (2, 2)
    assert stats.sent == len(events) and stats.errors == 0 and stats.clients == 1
    plugin.close()


def test_toolset_lookup_feeds_the_server(transport: MemoryTransport, factory: Any) -> None:
    plugin = make(factory, toolset_lookup=lambda name: "mcp-docs")
    plugin.on_pre_tool_call(tool_name="search", args={"q": "x"}, tool_call_id="c1")
    plugin.on_post_tool_call(tool_name="search", args={"q": "x"}, tool_call_id="c1", result="{}")
    plugin.flush(2.0)
    assert [e["data"]["server"] for e in transport.events] == ["docs", "docs"]
    plugin.close()


def test_agent_per_profile(transport: MemoryTransport, factory: Any) -> None:
    profiles = iter(["alpha", "beta", "default"])
    plugin = make(factory, profile=lambda: next(profiles))
    for _ in range(3):
        plugin.on_pre_api_request(model="m")
    plugin.flush(2.0)
    # One client (and one sending thread) per agent: compare without order.
    assert sorted(e["agent"]["id"] for e in transport.events) == ["alpha", "beta", "hermes"]
    assert plugin.stats.clients == 3
    plugin.close()


def test_profile_getter_failure_falls_back(transport: MemoryTransport, factory: Any) -> None:
    def broken() -> str:
        raise RuntimeError("no home")

    plugin = make(factory, profile=broken, default_agent_id="ops-bot")
    plugin.on_pre_api_request(model="m")
    plugin.flush(2.0)
    assert transport.events[0]["agent"]["id"] == "ops-bot"
    plugin.close()


def test_clients_are_evicted(transport: MemoryTransport, factory: Any) -> None:
    names = iter(f"agent-{i}" for i in range(10))
    plugin = make(factory, profile=lambda: next(names), max_clients=2)
    for _ in range(4):
        plugin.on_pre_api_request(model="m")
    time.sleep(0.5)
    assert plugin.stats.clients == 2
    assert plugin.close(2.0)
    assert plugin.stats.sent == 4
    assert len(transport.events) == 4


class FailingTransport:
    def __init__(self, delay: float = 0.0, retryable: bool = False) -> None:
        self.delay = delay
        self.retryable = retryable
        self.calls = 0

    def send(self, batch: list[bytes]) -> None:
        self.calls += 1
        time.sleep(self.delay)
        raise TransportError("down", retryable=self.retryable)


def failing_factory(transport: Any) -> Callable[[str, str], Client]:
    def make_client(agent_id: str, agent_name: str) -> Client:
        return Client(
            agent_id=agent_id,
            agent_name=agent_name,
            transport=transport,
            flush_interval=0.01,
            max_retries=0,
        )

    return make_client


def test_undenia_down_never_breaks_or_slows_hermes() -> None:
    errors: list[str] = []
    plugin = make(failing_factory(FailingTransport(delay=0.2)), on_error=errors.append)
    start = time.perf_counter()
    results = replay(plugin, "tool_call")
    elapsed = time.perf_counter() - start
    assert all(r is None for r in results)  # nothing blocks the tool
    assert elapsed < 0.2  # hooks never wait for the transport
    plugin.flush(3.0)
    stats = plugin.stats
    assert stats.dropped_after_retries >= 1
    assert stats.errors == 0  # transport errors are the client's, counted there
    plugin.close(0.5)


def test_dropped_events_are_announced(transport: MemoryTransport) -> None:
    good = {"ok": False}

    class Flaky:
        def send(self, batch: list[bytes]) -> None:
            if not good["ok"]:
                raise TransportError("down", retryable=False)
            transport.send(batch)

    plugin = make(failing_factory(Flaky()))
    plugin.on_pre_api_request(model="m")
    plugin.flush(2.0)
    good["ok"] = True
    plugin.on_post_api_request(model="m")
    plugin.flush(2.0)
    assert transport.events[0]["data"]["connector_dropped"] == 1
    plugin.close()


def test_connector_errors_are_contained(factory: Any) -> None:
    def broken_factory(agent_id: str, agent_name: str) -> Client:
        raise RuntimeError("cannot build a client")

    def broken_callback(message: str) -> None:
        raise ValueError("the callback is broken too")

    plugin = make(broken_factory, on_error=broken_callback)
    assert all(r is None for r in replay(plugin, "tool_call"))
    plugin.on_api_request_error(error={"type": "X"})
    plugin.on_pre_auxiliary_call(aux_task="t")
    plugin.on_post_auxiliary_call(aux_task="t")
    stats = plugin.stats
    assert stats.errors == 9  # 6 hooks of the scenario + 3 above
    assert stats.last_error == "hermes-undenia: RuntimeError"
    assert stats.model_calls == 0 and stats.tool_calls == 0


def test_unencodable_arguments_are_contained(factory: Any) -> None:
    errors: list[str] = []
    plugin = make(factory, on_error=errors.append)

    class Weird:
        def __str__(self) -> str:
            raise RuntimeError("cannot even print")

    plugin.on_pre_tool_call(tool_name="t", args=Weird(), tool_call_id="c")
    assert errors == ["hermes-undenia: RuntimeError"]
    plugin.close()


def test_auxiliary_hooks(transport: MemoryTransport, factory: Any) -> None:
    plugin = make(factory)
    plugin.on_pre_auxiliary_call(aux_task="compression", api_request_id="aux-1", model="m")
    plugin.on_post_auxiliary_call(
        aux_task="compression", api_request_id="aux-1", model="m", usage={"output_tokens": 3}
    )
    plugin.flush(2.0)
    data = [e["data"] for e in transport.events]
    assert [d["aux_task"] for d in data] == ["compression", "compression"]
    assert data[1]["tokens_out"] == 3
    assert plugin.stats.model_calls == 1
    assert "pre_auxiliary_call" not in make(factory, record_auxiliary=False).hooks()
    plugin.close()


# -- strict mode -------------------------------------------------------------------------


def test_strict_accepts_and_marks(transport: MemoryTransport, factory: Any) -> None:
    plugin = make(factory, strict=True)
    results = replay(plugin, "tool_call")
    assert all(r is None for r in results)
    plugin.flush(2.0)
    calls = [e for e in transport.events if e["kind"] == "mcp.call"]
    assert len(calls) == 1 and calls[0]["data"]["declared_before_call"] is True
    stats = plugin.stats
    assert (stats.strict_declared, stats.strict_refused, stats.tool_calls) == (1, 0, 1)
    plugin.close()


def test_strict_blocks_when_undenia_refuses() -> None:
    plugin = make(failing_factory(FailingTransport()), strict=True)
    directive = plugin.on_pre_tool_call(tool_name="write_file", args={}, tool_call_id="c")
    assert directive == {"action": "block", "message": STRICT_REFUSAL}
    assert plugin.stats.strict_refused == 1
    plugin.close(0.5)


def test_strict_blocks_on_timeout() -> None:
    errors: list[str] = []
    plugin = make(
        failing_factory(FailingTransport(delay=1.0)),
        strict=True,
        strict_timeout=0.1,
        on_error=errors.append,
    )
    start = time.perf_counter()
    directive = plugin.on_pre_tool_call(tool_name="terminal", args={}, tool_call_id="c")
    assert time.perf_counter() - start < 0.9
    assert directive is not None and directive["action"] == "block"
    assert errors == ["hermes-undenia: strict: TimeoutError"]
    plugin.close(0.1)


def test_strict_blocks_on_connector_error() -> None:
    def broken_factory(agent_id: str, agent_name: str) -> Client:
        raise RuntimeError("no client")

    plugin = make(broken_factory, strict=True)
    directive = plugin.on_pre_tool_call(tool_name="terminal", args={})
    assert directive is not None and directive["action"] == "block"
    plugin.close()


def test_strict_is_thread_safe(transport: MemoryTransport, factory: Any) -> None:
    plugin = make(factory, strict=True)
    results: list[Any] = []

    def call(i: int) -> None:
        results.append(plugin.on_pre_tool_call(tool_name="t", args={"i": i}, tool_call_id=f"c{i}"))

    threads = [threading.Thread(target=call, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [None] * 12
    assert plugin.stats.strict_declared == 12
    plugin.close()


# -- configuration -------------------------------------------------------------------------


def test_plugin_from_env() -> None:
    plugin = plugin_from_env(
        {
            "UNDENIA_ENDPOINT": "unix:///nonexistent/undenia.sock",
            "UNDENIA_HERMES_AGENT_ID": "fleet",
            "UNDENIA_HERMES_DEFAULT_AGENT": "home",
            "UNDENIA_HERMES_AUXILIARY": "no",
            "UNDENIA_HERMES_STRICT": "true",
            "UNDENIA_HERMES_STRICT_TIMEOUT": "1.5",
        }
    )
    assert plugin._strict is True and plugin._strict_timeout == 1.5
    assert plugin._agent_id == "fleet" and plugin._default_agent_id == "home"
    assert "pre_auxiliary_call" not in plugin.hooks()
    defaults = plugin_from_env({})
    assert defaults._strict is False and "pre_auxiliary_call" in defaults.hooks()


@pytest.mark.parametrize(
    "kwargs",
    [{"default_agent_id": ""}, {"max_clients": 0}, {"strict_timeout": 0}, {"strict_timeout": 60}],
)
def test_invalid_options(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"must not be empty|out of range"):
        UndeniaPlugin(**kwargs)


def test_default_client_uses_the_endpoint(sink: Any) -> None:
    plugin = UndeniaPlugin(sink.endpoint, profile=lambda: "coder", toolset_lookup=lambda n: None)
    plugin.on_pre_api_request(model="m", provider="custom")
    assert plugin.flush(3.0)
    deadline = time.monotonic() + 3.0
    while not sink.events and time.monotonic() < deadline:
        time.sleep(0.02)  # the sink's thread reads what the client sent
    assert sink.events[0]["kind"] == "llm.request"
    plugin.close()


def test_registry_toolset_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    class Registry:
        def get_toolset_for_tool(self, name: str) -> str | None:
            return {"read_file": "file"}.get(name)

    module = types.ModuleType("tools.registry")
    module.registry = Registry()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "tools", types.ModuleType("tools"))
    monkeypatch.setitem(sys.modules, "tools.registry", module)
    assert _registry_toolset("read_file") == "file"
    assert _registry_toolset("unknown") is None
    monkeypatch.setitem(sys.modules, "tools.registry", None)
    assert _registry_toolset("read_file") is None


def test_active_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    from hermes_undenia._plugin import _active_profile

    module = types.ModuleType("hermes_cli.profiles")
    module.get_active_profile_name = lambda: "coder"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "hermes_cli", types.ModuleType("hermes_cli"))
    monkeypatch.setitem(sys.modules, "hermes_cli.profiles", module)
    assert _active_profile() == "coder"
    monkeypatch.setitem(sys.modules, "hermes_cli.profiles", None)
    assert _active_profile() is None
