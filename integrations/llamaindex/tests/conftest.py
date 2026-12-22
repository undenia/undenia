# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from typing import Any

import pytest
from undenia.client import Client

from undenia_llamaindex import UndeniaRecorder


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
def recorder(factory: Any) -> Iterator[UndeniaRecorder]:
    """A recorder attached to LlamaIndex's root dispatcher for the test."""
    instance = UndeniaRecorder(client_factory=factory, default_agent_id="tests")
    instance.attach()
    yield instance
    instance.detach()
    instance.close(timeout=1.0)


def events_of(recorder: UndeniaRecorder, transport: MemoryTransport) -> list[dict[str, Any]]:
    assert recorder.flush(timeout=5.0)
    return transport.events


def kinds(events: list[dict[str, Any]]) -> list[str]:
    return [e["kind"] for e in events]
