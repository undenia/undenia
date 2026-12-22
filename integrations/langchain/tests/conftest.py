# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
from undenia.client import Client

from langchain_undenia import UndeniaCallbackHandler


class MemoryTransport:
    """Collects the declared events a client sends."""

    def __init__(self) -> None:
        self.lines: list[bytes] = []
        self._lock = threading.Lock()

    def send(self, batch: list[bytes]) -> None:
        with self._lock:
            self.lines.extend(batch)

    @property
    def events(self) -> list[dict[str, Any]]:
        with self._lock:
            return [json.loads(line) for line in self.lines]

    @property
    def wire(self) -> bytes:
        with self._lock:
            return b"\n".join(self.lines)


def wait_events(
    transport: MemoryTransport, count: int, timeout: float = 5.0
) -> list[dict[str, Any]]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events = transport.events
        if len(events) >= count:
            return events
        time.sleep(0.01)
    return transport.events


@pytest.fixture
def transport() -> MemoryTransport:
    return MemoryTransport()


@pytest.fixture
def factory(transport: MemoryTransport) -> Iterator[Any]:
    clients: list[Client] = []

    def make(agent_id: str, agent_name: str) -> Client:
        client = Client(
            agent_id=agent_id,
            agent_name=agent_name,
            transport=transport,
            flush_interval=0.01,
        )
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.close(timeout=1.0)


@pytest.fixture
def handler(factory: Any) -> Iterator[UndeniaCallbackHandler]:
    instance = UndeniaCallbackHandler(client_factory=factory, default_agent_id="tests")
    yield instance
    instance.close(timeout=1.0)


def events_of(handler: UndeniaCallbackHandler, transport: MemoryTransport) -> list[dict[str, Any]]:
    assert handler.flush(timeout=5.0)
    return transport.events


def _probe_tool_call_id() -> bool:
    """Whether this LangChain passes the model's tool call id to ``on_tool_start``.

    Recent langchain-core releases do (``tool_call_id``); 1.0 does not.
    """
    from langchain_core.callbacks import BaseCallbackHandler
    from langchain_core.tools import tool

    seen: list[object] = []

    class Probe(BaseCallbackHandler):
        def on_tool_start(self, serialized: Any, input_str: str, **kwargs: Any) -> None:
            seen.append(
                kwargs.get("tool_call_id") or (kwargs.get("metadata") or {}).get("lc_tool_call_id")
            )

    @tool
    def probe(x: int) -> int:
        """Probe."""
        return x

    probe.invoke(
        {"name": "probe", "args": {"x": 1}, "id": "call_probe", "type": "tool_call"},
        config={"callbacks": [Probe()]},
    )
    return seen == ["call_probe"]


PASSES_TOOL_CALL_ID = _probe_tool_call_id()
