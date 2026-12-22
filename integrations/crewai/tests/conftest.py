# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

# Before CrewAI is imported: no telemetry, no tracing prompt, no network.
os.environ.setdefault("CREWAI_TESTING", "true")
os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")
os.environ.setdefault("CREWAI_STORAGE_DIR", tempfile.mkdtemp(prefix="crewai-undenia-tests-"))

import pytest
from undenia.client import Client

FIXTURES = Path(__file__).resolve().parent / "fixtures"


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
    def raw(self) -> str:
        with self._lock:
            return b"\n".join(self.lines).decode()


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


def load_fixture(name: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = json.loads((FIXTURES / name).read_text())
    return records


def fixture_names() -> list[str]:
    return sorted(p.name for p in FIXTURES.glob("crewai-*.json"))


HANDLERS = {
    "CrewKickoffStartedEvent": "_on_crew_started",
    "LLMCallStartedEvent": "_on_llm_started",
    "LLMCallCompletedEvent": "_on_llm_completed",
    "LLMCallFailedEvent": "_on_llm_failed",
    "ToolUsageStartedEvent": "_on_tool_started",
    "ToolUsageFinishedEvent": "_on_tool_finished",
    "ToolUsageErrorEvent": "_on_tool_error",
}


def replay(listener: Any, records: list[dict[str, Any]]) -> None:
    """Feed recorded CrewAI events to a listener's handlers, as CrewAI's bus would."""
    for record in records:
        getattr(listener, HANDLERS[record["class"]])(record["source"], record["event"])


@pytest.fixture
def make_listener(factory: Any) -> Iterator[Any]:
    """Build listeners registered on CrewAI's bus for the test only."""
    from crewai.events import crewai_event_bus

    from crewai_undenia import UndeniaListener

    created: list[Any] = []
    with crewai_event_bus.scoped_handlers():

        def make(**kwargs: Any) -> Any:
            kwargs.setdefault("client_factory", factory)
            listener = UndeniaListener(**kwargs)
            created.append(listener)
            return listener

        yield make
        for listener in created:
            listener.close(timeout=2.0)
            listener.disable()


def wait_for(predicate: Any, timeout: float = 5.0) -> bool:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


def _pair_id(event: dict[str, Any]) -> Any:
    return event["data"].get("request_id", event["data"].get("call_id"))


def in_call_order(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Check that each call is a pair of adjacent events, and sort pairs by start time.

    CrewAI runs handlers concurrently: the pairs of two calls that end at the
    same moment can reach the chain in either order (``started_at`` keeps the
    real order), but the two events of a pair are always adjacent, start first.
    """
    assert len(events) % 2 == 0, [e["kind"] for e in events]
    pairs = [events[i : i + 2] for i in range(0, len(events), 2)]
    for first, second in pairs:
        assert first["kind"] in {"llm.request", "mcp.call"}, first["kind"]
        assert (
            second["kind"]
            == {"llm.request": "llm.response", "mcp.call": "mcp.result"}[first["kind"]]
        )
        assert _pair_id(first) == _pair_id(second)
    pairs.sort(key=lambda p: p[0]["data"].get("started_at") or p[1]["data"].get("ended_at", ""))
    return [e for pair in pairs for e in pair]
