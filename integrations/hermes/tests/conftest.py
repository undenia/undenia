# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from undenia.client import Client

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE_FILES = sorted(FIXTURES.glob("hermes-*.json"))


def load_fixture(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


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


class SocketSink:
    """A stand-in for the Undenia sensor: newline-delimited JSON on a Unix socket."""

    def __init__(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="ud-")  # short: Unix socket paths are limited
        self.path = os.path.join(self.dir, "sdk.sock")
        self.lines: list[bytes] = []
        self._lock = threading.Lock()
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(self.path)
        self._sock.listen(16)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    @property
    def endpoint(self) -> str:
        return f"unix://{self.path}"

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            with conn:
                data = b""
                while chunk := conn.recv(65536):
                    data += chunk
            with self._lock:
                self.lines.extend(line for line in data.split(b"\n") if line)

    @property
    def raw(self) -> bytes:
        with self._lock:
            return b"\n".join(self.lines)

    @property
    def events(self) -> list[dict[str, Any]]:
        with self._lock:
            return [json.loads(line) for line in self.lines]

    def close(self) -> None:
        self._sock.close()
        with __import__("contextlib").suppress(OSError):
            os.unlink(self.path)
            os.rmdir(self.dir)


@pytest.fixture
def sink() -> Iterator[SocketSink]:
    s = SocketSink()
    yield s
    s.close()
