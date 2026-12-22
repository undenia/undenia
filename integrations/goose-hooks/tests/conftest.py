# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import io
import json
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
from undenia.client import Client, TransportError

from undenia_goose_hooks import HookConfig

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE_FILES = sorted(FIXTURES.glob("goose-*.json"))


def load_fixture(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def version_of(path: Path) -> tuple[int, ...]:
    return tuple(int(p) for p in path.stem.removeprefix("goose-").split("."))


class MemoryTransport:
    """Collects the declared events a client sends; can be told to fail."""

    def __init__(self, fail: Exception | None = None) -> None:
        self.lines: list[bytes] = []
        self.fail = fail
        self._lock = threading.Lock()

    def send(self, batch: list[bytes]) -> None:
        if self.fail is not None:
            raise self.fail
        with self._lock:
            self.lines.extend(batch)

    @property
    def events(self) -> list[dict[str, Any]]:
        with self._lock:
            return [json.loads(line) for line in self.lines]


Factory = Callable[[HookConfig, Mapping[str, str]], Client]


def make_factory(transport: MemoryTransport) -> Factory:
    def make(config: HookConfig, env: Mapping[str, str]) -> Client:
        return Client(
            agent_id=env.get("UNDENIA_GOOSE_AGENT_ID") or config.agent_id,
            agent_name=config.agent_name,
            transport=transport,
            flush_interval=0.01,
            max_retries=0,
            timeout=config.timeout,
        )

    return make


@pytest.fixture
def transport() -> MemoryTransport:
    return MemoryTransport()


@pytest.fixture
def factory(transport: MemoryTransport) -> Factory:
    return make_factory(transport)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return {"XDG_STATE_HOME": str(tmp_path / "state"), "PLUGIN_ROOT": str(tmp_path / "plugin")}


def stdin(payload: object) -> io.BytesIO:
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return io.BytesIO(raw)


FAILING = TransportError("https: ConnectionRefusedError", retryable=True)
