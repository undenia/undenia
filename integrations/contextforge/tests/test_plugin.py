# SPDX-License-Identifier: Apache-2.0
"""The plugin on its own: pairing, failures and strict mode."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from cpex.framework import (
    GlobalContext,
    PluginContext,
    ToolPostInvokePayload,
    ToolPreInvokePayload,
)
from undenia.client import TransportError

from contextforge_undenia import STRICT_REFUSAL_CODE, UndeniaPlugin

from .conftest import FIXTURES, MemoryTransport, plugin_config, recorded_context

Make = Callable[..., UndeniaPlugin]
OK = {"content": [{"type": "text", "text": "SECRET"}], "isError": False}


def context() -> PluginContext:
    return PluginContext(global_context=GlobalContext(request_id="r", user="erin@corp.test"))


def pre(name: str = "t") -> ToolPreInvokePayload:
    return ToolPreInvokePayload(name=name, args={"q": "SECRET"})


def post(result: Any = OK) -> ToolPostInvokePayload:
    return ToolPostInvokePayload(name="t", result=result)


class Down:
    def send(self, batch: list[bytes]) -> None:
        raise TransportError("down", retryable=True)


class Hangs:
    def send(self, batch: list[bytes]) -> None:
        time.sleep(1.0)


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
async def test_replay(path: Path, make: Make, transport: MemoryTransport) -> None:
    plugin = make()
    context_: Any = None
    for record in json.loads(path.read_text()):
        payload = record["payload"]
        if record["hook"] == "tool_pre_invoke":
            context_ = recorded_context(record)
            answer: Any = await plugin.tool_pre_invoke(ToolPreInvokePayload(**payload), context_)
        else:
            answer = await plugin.tool_post_invoke(ToolPostInvokePayload(**payload), context_)
        assert answer.continue_processing is True
        assert answer.modified_payload is None
    assert plugin.flush()
    call, result, call2, result2 = transport.events
    assert call["data"]["call_id"] == result["data"]["call_id"] != call2["data"]["call_id"]
    assert call["data"]["args_sha256"] == result["data"]["args_sha256"]
    assert result2["data"]["status"] == "error"
    assert b"MARK" not in transport.raw
    assert b"erin" not in transport.raw
    stats = plugin.stats
    assert (stats.tool_calls, stats.tool_results, stats.tool_errors) == (2, 1, 1)
    assert (stats.errors, stats.unmatched, stats.sent) == (0, 0, 4)


async def test_post_hook_run_twice_is_recorded_once(make: Make, transport: MemoryTransport) -> None:
    plugin, ctx = make(), context()
    await plugin.tool_pre_invoke(pre(), ctx)
    await plugin.tool_post_invoke(post(), ctx)
    await plugin.tool_post_invoke(post(), ctx)
    plugin.flush()
    assert [e["kind"] for e in transport.events] == ["mcp.call", "mcp.result"]


async def test_post_without_pre_is_marked(make: Make, transport: MemoryTransport) -> None:
    plugin = make()
    await plugin.tool_post_invoke(post(), context())
    plugin.flush()
    assert transport.events[0]["data"]["call_missing"] is True
    assert plugin.stats.unmatched == 1


async def test_undenia_down_or_slow_does_not_change_or_slow_a_call(make: Make) -> None:
    for transport in (Down(), Hangs()):
        plugin, ctx = make(to=transport), context()
        started = time.monotonic()
        for _ in range(20):
            assert (await plugin.tool_pre_invoke(pre(), ctx)).continue_processing
            assert (await plugin.tool_post_invoke(post(), ctx)).continue_processing
        assert time.monotonic() - started < 0.5


async def test_losses_are_chained(make: Make, transport: MemoryTransport) -> None:
    class Flaky(MemoryTransport):
        failing = True

        def send(self, batch: list[bytes]) -> None:
            if self.failing:
                raise TransportError("down", retryable=False)
            super().send(batch)

    flaky = Flaky()
    plugin, ctx = make(to=flaky), context()
    await plugin.tool_pre_invoke(pre(), ctx)
    plugin.flush()
    flaky.failing = False
    await plugin.tool_post_invoke(post(), ctx)
    plugin.flush()
    assert flaky.events[0]["data"]["connector_dropped"] == 1


async def test_errors_are_contained(make: Make) -> None:
    seen: list[str] = []

    def on_error(message: str) -> None:
        seen.append(message)
        raise RuntimeError

    plugin = make(on_error=on_error)
    broken: Any = object()
    assert (await plugin.tool_pre_invoke(broken, broken)).continue_processing
    assert (await plugin.tool_post_invoke(broken, broken)).continue_processing
    assert plugin.stats.errors == len(seen) == 2

    class BrokenClient:
        stats = property(lambda self: 1 / 0)

        def close(self, timeout: float) -> None:
            raise RuntimeError

    client: Any = BrokenClient()
    plugin = UndeniaPlugin(plugin_config(), client=client, environ={})
    assert (await plugin.tool_pre_invoke(pre(), context())).continue_processing
    await plugin.shutdown()


async def test_strict_accepts(make: Make, transport: MemoryTransport) -> None:
    plugin, ctx = make(strict=True), context()
    assert plugin.strict
    assert (await plugin.tool_pre_invoke(pre(), ctx)).continue_processing
    # Sent before the call runs, not queued.
    assert transport.events[0]["data"]["declared_before_call"] is True
    await plugin.tool_post_invoke(post(), ctx)
    await plugin.shutdown()
    assert [e["kind"] for e in transport.events] == ["mcp.call", "mcp.result"]
    assert plugin.stats.strict_declared == 1


@pytest.mark.parametrize("transport_", [Down(), Hangs()], ids=["down", "hangs"])
async def test_strict_refuses(make: Make, transport_: Any) -> None:
    plugin = make(to=transport_, strict="true", strict_timeout=0.2)
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    ticker = asyncio.create_task(tick())
    answer = await plugin.tool_pre_invoke(pre(), context())
    ticker.cancel()
    assert answer.continue_processing is False
    assert answer.violation is not None
    assert answer.violation.code == STRICT_REFUSAL_CODE
    assert "SECRET" not in answer.violation.model_dump_json()
    assert plugin.stats.strict_refused == 1
    if isinstance(transport_, Hangs):
        assert ticks > 5  # the event loop kept running


async def test_strict_refusal_is_chained_when_undenia_comes_back(make: Make) -> None:
    class Back(MemoryTransport):
        calls = 0

        def send(self, batch: list[bytes]) -> None:
            self.calls += 1
            if self.calls == 1:
                raise TransportError("down", retryable=True)
            super().send(batch)

    back = Back()
    plugin = make(to=back, strict=True)
    assert not (await plugin.tool_pre_invoke(pre(), context())).continue_processing
    plugin.flush()
    call, result = back.events
    assert call["data"]["strict_refused"] is True
    assert (result["data"]["status"], result["data"]["error"]) == (
        "blocked",
        "undenia_not_recorded",
    )
    assert call["data"]["call_id"] == result["data"]["call_id"]


async def test_strict_refuses_on_a_connector_error(make: Make) -> None:
    broken: Any = object()
    assert not (await make(strict=True).tool_pre_invoke(broken, broken)).continue_processing


def test_settings() -> None:
    env = {
        "UNDENIA_ENDPOINT": "unix:///tmp/none.sock",
        "UNDENIA_CONTEXTFORGE_AGENT_ID": "gw-1",
        "UNDENIA_CONTEXTFORGE_STRICT": "yes",
        "UNDENIA_CONTEXTFORGE_STRICT_TIMEOUT": "5",
    }
    plugin = UndeniaPlugin(plugin_config(queue_size=10), environ=env)
    assert plugin.strict
    assert plugin._client.agent["id"] == "gw-1"
    # The plugin's own settings win over the environment.
    assert not UndeniaPlugin(plugin_config(strict="off"), environ=env).strict


@pytest.mark.parametrize(
    ("mode", "settings", "message"),
    [
        ("sequential", {"stric": True}, "unknown Undenia plugin settings: stric"),
        ("sequential", {"strict": "maybe"}, "strict must be true or false"),
        ("sequential", {"strict_timeout": "soon"}, "must be a number"),
        ("sequential", {"strict_timeout": 60}, "out of range"),
        ("audit", {"strict": True}, "mode: sequential"),
    ],
)
def test_wrong_settings_are_refused(mode: str, settings: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        UndeniaPlugin(plugin_config(mode, **settings), environ={})


def test_forgets_old_calls(make: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("contextforge_undenia._plugin._MAX_CLOSED", 2)
    plugin = make()
    assert all(plugin._close(c) for c in "abc")
    assert not plugin._close("c")
    assert len(plugin._closed) == 2
