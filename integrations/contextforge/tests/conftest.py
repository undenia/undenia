# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import socket
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from cpex.framework import GlobalContext, PluginConfig, PluginContext
from undenia.client import Client

from contextforge_undenia import UndeniaPlugin

FIXTURES = sorted((Path(__file__).parent / "fixtures").glob("*.json"))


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


class FakeSensor:
    """Accepts newline-delimited declared events on a Unix socket, like the sensor."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lines: list[bytes] = []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(path))
        self.sock.listen()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                data = b""
                while chunk := conn.recv(65536):
                    data += chunk
                self.lines += [line for line in data.split(b"\n") if line]

    @property
    def events(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.lines]

    def close(self) -> None:
        self.sock.close()
        self.path.unlink(missing_ok=True)


def plugin_config(mode: str = "sequential", **settings: Any) -> PluginConfig:
    return PluginConfig(
        name="Undenia",
        kind="contextforge_undenia.UndeniaPlugin",
        hooks=["tool_pre_invoke", "tool_post_invoke"],
        mode=mode,
        config=settings,
    )


def recorded_context(record: dict[str, Any]) -> PluginContext:
    """The plugin context of a recorded hook call, with its metadata as mappings."""
    recorded = record["global_context"]
    return PluginContext(
        global_context=GlobalContext(
            request_id=recorded["request_id"],
            user=recorded["user"],
            tenant_id=recorded["tenant_id"],
            server_id=recorded["server_id"],
            metadata=recorded["metadata"],
        )
    )


@pytest.fixture
def transport() -> MemoryTransport:
    return MemoryTransport()


@pytest.fixture
def make(transport: MemoryTransport) -> Iterator[Callable[..., UndeniaPlugin]]:
    """Builds a plugin whose client writes to ``transport`` (or to another one)."""
    clients: list[Client] = []

    def build(
        mode: str = "sequential",
        *,
        to: Any = None,
        on_error: Callable[[str], None] | None = None,
        **settings: Any,
    ) -> UndeniaPlugin:
        client = Client(
            agent_id="contextforge",
            transport=to or transport,
            flush_interval=0.01,
            max_retries=0,
        )
        clients.append(client)
        return UndeniaPlugin(
            plugin_config(mode, **settings), client=client, environ={}, on_error=on_error
        )

    yield build
    for client in clients:
        client.close(timeout=1.0)
