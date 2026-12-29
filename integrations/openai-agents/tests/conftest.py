# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from typing import Any

import pytest
from undenia.client import Client

from openai_agents_undenia import UndeniaTracingProcessor

from .fake_openai import serve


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
    def raw(self) -> bytes:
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
def processor(factory: Any) -> Iterator[UndeniaTracingProcessor]:
    proc = UndeniaTracingProcessor(client_factory=factory)
    yield proc
    proc.close(timeout=1.0)


@pytest.fixture(scope="session")
def fake_openai() -> Iterator[str]:
    with serve() as url:
        yield url


def trace_processors() -> list[Any]:
    """The SDK's current trace processors."""
    from agents import tracing

    getter = getattr(tracing, "get_trace_processors", None)
    if getter is not None:
        return list(getter())
    # older SDKs: no public getter
    provider: Any = tracing.get_trace_provider()
    return list(provider._multi_processor._processors)


@pytest.fixture
def installed(processor: UndeniaTracingProcessor) -> Iterator[UndeniaTracingProcessor]:
    """The processor as the SDK's only trace processor, restored afterwards."""
    from agents import tracing

    before = trace_processors()
    set_trace_processors = tracing.set_trace_processors
    set_trace_processors([processor])
    yield processor
    set_trace_processors(before)
