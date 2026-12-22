# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from typing import Any

import pytest
from undenia.client import Client

from google_adk_undenia import UndeniaPlugin

from .fake_gemini import FAKE_KEY, serve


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
def plugin(factory: Any) -> Iterator[UndeniaPlugin]:
    plug = UndeniaPlugin(client_factory=factory, environ={})
    yield plug
    plug.shutdown(timeout=1.0)


@pytest.fixture(scope="session")
def fake_gemini() -> Iterator[str]:
    """The fake Gemini API, with ADK's Gemini model class pointed at it."""
    saved = {k: os.environ.get(k) for k in ("GOOGLE_GEMINI_BASE_URL", "GOOGLE_API_KEY")}
    with serve() as url:
        os.environ["GOOGLE_GEMINI_BASE_URL"] = url
        os.environ["GOOGLE_API_KEY"] = FAKE_KEY
        os.environ.pop("GOOGLE_GENAI_USE_VERTEXAI", None)
        os.environ.pop("GEMINI_API_KEY", None)
        yield url
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
