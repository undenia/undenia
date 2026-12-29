# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Callable, Iterator
from typing import Any

# Read when DSPy is imported: the tests have a cache of their own.
os.environ["DSPY_CACHEDIR"] = tempfile.mkdtemp(prefix="dspy-undenia-tests-")

import dspy
import pytest
from undenia.client import Client, TransportError

import dspy_undenia
from dspy_undenia import UndeniaCallback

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
def enable(factory: Any) -> Iterator[Callable[..., UndeniaCallback]]:
    """``dspy_undenia.enable()`` with the memory transport; turned off again afterwards."""

    def make(**options: Any) -> UndeniaCallback:
        return dspy_undenia.enable(client_factory=factory, environ={}, **options)

    yield make
    dspy_undenia.disable()
    dspy.configure(callbacks=[])


@pytest.fixture(scope="session")
def _server() -> Iterator[str]:
    with serve() as url:
        yield url


@pytest.fixture
def openai_url(_server: str) -> str:
    Handler.seen.clear()
    scenarios.RAN.clear()
    return _server
