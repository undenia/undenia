# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Iterator
from typing import Any

os.environ["HAYSTACK_TELEMETRY_ENABLED"] = "False"  # read when Haystack is imported

import pytest
from haystack import tracing
from undenia.client import Client, TransportError

from undenia_haystack import UndeniaTracer

from . import scenarios
from .fake_openai import Handler, serve


class MemoryTransport:
    """Collects the declared events a client sends; refuses them when ``down``."""

    def __init__(self) -> None:
        self.lines: list[bytes] = []
        self.down = False
        self._lock = threading.Lock()

    def send(self, batch: list[bytes]) -> None:
        if self.down:
            raise TransportError("down", retryable=True)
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
def factory(transport: MemoryTransport) -> Callable[[str, str], Client]:
    def make(agent_id: str, agent_name: str) -> Client:
        return Client(
            agent_id=agent_id, agent_name=agent_name, transport=transport, flush_interval=0.01
        )

    return make


@pytest.fixture
def make_tracer(factory: Any) -> Iterator[Callable[..., UndeniaTracer]]:
    """Build an enabled tracer; Haystack's tracing is turned off again afterwards."""
    made: list[UndeniaTracer] = []

    def make(**options: Any) -> UndeniaTracer:
        tracer = UndeniaTracer(client_factory=factory, **options)
        tracing.enable_tracing(tracer)
        made.append(tracer)
        return tracer

    yield make
    tracing.disable_tracing()
    for tracer in made:
        tracer.close(timeout=1.0)


@pytest.fixture(scope="session")
def _server() -> Iterator[str]:
    with serve() as url:
        yield url


@pytest.fixture
def openai_url(_server: str) -> str:
    Handler.seen.clear()
    scenarios.RAN.clear()
    return _server
