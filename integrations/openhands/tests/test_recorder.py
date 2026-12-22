# SPDX-License-Identifier: Apache-2.0
"""The recorder: identity, pairing, de-duplication, failure isolation, no content leak."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, ClassVar

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from undenia.client import Client, TransportError

from openhands_undenia import STRICT_REFUSAL, Recorder
from openhands_undenia._recorder import (
    ConversationCallback,
    current_session_id,
    mcp_server_names,
    to_jsonable,
)

from .conftest import MemoryTransport

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "events.json").read_text())
EVENTS: list[dict[str, Any]] = FIXTURE["events"]
ACP_EVENTS: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "acp_events.json").read_text()
)["events"]


def recorder(factory: Any, **kwargs: Any) -> Recorder:
    return Recorder(client_factory=factory, **kwargs)


def test_replays_a_conversation(factory: Any, transport: MemoryTransport) -> None:
    rec = recorder(factory)
    callback = rec.for_conversation("conv-42", "Agent")
    for event in EVENTS:
        callback(event)
    assert rec.flush(2.0)
    events = transport.events
    calls = [e for e in events if e["kind"] == "mcp.call"]
    results = [e for e in events if e["kind"] == "mcp.result"]
    actions = [e for e in EVENTS if e["kind"] == "ActionEvent"]
    assert len(calls) == len(actions) == len(results)
    assert all(e["agent"] == {"id": "conv-42", "name": "OpenHands Agent"} for e in events)
    assert all(e["type"] == "declared" for e in events)
    by_call = {e["data"]["call_id"]: e["data"] for e in calls}
    for r in results:
        assert r["data"]["args_sha256"] == by_call[r["data"]["call_id"]]["args_sha256"]
    stats = rec.stats
    assert stats.events_recorded == len(calls) + len(results)
    assert stats.events_ignored == 2  # system prompt and user message
    assert stats.clients == 1 and stats.sent == len(events)
    assert rec.close(2.0)
    assert rec.stats.sent == len(events)


def test_duplicates_are_skipped(factory: Any, transport: MemoryTransport) -> None:
    rec = recorder(factory)
    callback = rec.for_conversation("c")
    action = next(e for e in EVENTS if e["kind"] == "ActionEvent")
    callback(action)
    callback(action)
    rec.flush(2.0)
    assert len(transport.events) == 1
    assert rec.stats.duplicates_skipped == 1


def test_fixed_agent_id(factory: Any, transport: MemoryTransport) -> None:
    rec = recorder(factory, agent_id="  ci-bot ")
    rec.for_conversation("conv-1", "Agent")(next(e for e in EVENTS if e["kind"] == "ActionEvent"))
    rec.flush(2.0)
    [event] = transport.events
    assert event["agent"]["id"] == "ci-bot"
    assert event["data"]["conversation_id"] == "conv-1"


def test_unbound_callback_uses_default_agent(factory: Any, transport: MemoryTransport) -> None:
    rec = recorder(factory)
    callback = ConversationCallback(rec)
    assert callback.conversation_id is None
    callback(next(e for e in EVENTS if e["kind"] == "ActionEvent"))
    rec.flush(2.0)
    [event] = transport.events
    assert event["agent"] == {"id": "openhands", "name": "OpenHands"}
    assert "conversation_id" not in event["data"]


def test_identity_remembers_names(factory: Any) -> None:
    rec = recorder(factory, max_clients=1)
    assert rec.identity("c1", "CodeActAgent") == ("c1", "OpenHands CodeActAgent")
    assert rec.identity("c1") == ("c1", "OpenHands CodeActAgent")
    assert rec.name_of("c1") == "OpenHands CodeActAgent"
    for i in range(10):
        rec.remember_name(f"x{i}", "n")
    assert rec.name_of("c1") is None  # bounded
    assert rec.identity("c2") == ("c2", "OpenHands")


def test_arguments_are_checked() -> None:
    with pytest.raises(ValueError, match="agent_id"):
        Recorder(agent_id=" ")
    with pytest.raises(ValueError, match="max_clients"):
        Recorder(max_clients=0)


def test_unknown_objects_are_ignored(factory: Any) -> None:
    rec = recorder(factory)
    rec.record(object(), "c", None)
    rec.record(42, "c", None)
    assert rec.stats.events_ignored == 2
    assert rec.stats.errors == 0


def test_model_objects_are_read_through_model_dump(
    factory: Any, transport: MemoryTransport
) -> None:
    class FakeEvent:
        model_fields: ClassVar[dict[str, Any]] = {
            "id": None,
            "tool_name": None,
            "tool_call_id": None,
            "action": None,
        }

        def model_dump(self, mode: str, include: set[str] | None) -> dict[str, Any]:
            assert mode == "json"
            assert include == {"id", "tool_name", "tool_call_id", "action"}
            return {"id": "e1", "tool_name": "x", "tool_call_id": "c", "action": {"kind": "A"}}

    FakeEvent.__name__ = "ActionEvent"
    data = to_jsonable(FakeEvent())
    assert data is not None and data["kind"] == "ActionEvent"
    rec = recorder(factory)
    rec.record(FakeEvent(), "c", None)
    rec.flush(2.0)
    assert [e["kind"] for e in transport.events] == ["mcp.call"]


def test_errors_never_reach_openhands(factory: Any) -> None:
    seen: list[str] = []

    def broken_on_error(message: str) -> None:
        seen.append(message)
        raise RuntimeError("broken callback")

    def broken_factory(agent_id: str, agent_name: str) -> Client:
        raise RuntimeError("cannot build a client")

    rec = Recorder(client_factory=broken_factory, on_error=broken_on_error)
    rec.for_conversation("c")(next(e for e in EVENTS if e["kind"] == "ActionEvent"))
    assert rec.stats.errors == 1
    assert rec.stats.last_error == "openhands-undenia: RuntimeError"
    assert seen == ["openhands-undenia: RuntimeError"]

    class Exploding:
        model_fields: ClassVar[dict[str, Any]] = {}

        def model_dump(self, **_: Any) -> dict[str, Any]:
            raise ValueError("cannot serialize")

    rec.record(Exploding(), None, None)
    assert rec.stats.errors == 2


class FailingTransport:
    def __init__(self) -> None:
        self.calls = 0

    def send(self, batch: list[bytes]) -> None:
        self.calls += 1
        raise TransportError("undenia is down", retryable=False)


def test_undenia_down_is_counted_and_chained(transport: MemoryTransport) -> None:
    failing = FailingTransport()
    clients: list[Client] = []

    def make(agent_id: str, agent_name: str) -> Client:
        target = failing if not clients else transport
        client = Client(agent_id=agent_id, transport=target, flush_interval=0.01, max_retries=0)
        clients.append(client)
        return client

    rec = Recorder(client_factory=make, max_clients=1)
    actions = [e for e in EVENTS if e["kind"] == "ActionEvent"]
    rec.for_conversation("down")(actions[0])
    rec.flush(2.0)
    deadline = time.monotonic() + 5
    while rec.stats.dropped_after_retries + rec.stats.rejected == 0:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    # A second conversation evicts the first client; its next event carries the count.
    rec.for_conversation("up")(actions[1])
    rec.flush(2.0)
    [event] = transport.events
    assert event["data"]["connector_dropped"] >= 1
    deadline = time.monotonic() + 5
    while rec.stats.clients != 1:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    rec.close(2.0)


class SlowTransport:
    def send(self, batch: list[bytes]) -> None:
        time.sleep(5)


def test_a_slow_undenia_does_not_slow_openhands() -> None:
    rec = Recorder(transport=SlowTransport(), flush_interval=0.01, timeout=0.5)
    callback = rec.for_conversation("slow")
    start = time.monotonic()
    for event in EVENTS * 20:
        callback({**event, "id": f"{event['id']}-{time.monotonic_ns()}"})
    assert time.monotonic() - start < 2.0
    threading.Thread(target=rec.close, args=(0.1,), daemon=True).start()


def test_current_session_id_outside_a_conversation() -> None:
    assert current_session_id() is None


MARK = st.text(
    alphabet=st.characters(min_codepoint=0x41, max_codepoint=0x5A), min_size=12, max_size=40
)


@settings(max_examples=60, deadline=None)  # type: ignore[untyped-decorator]
@given(secret=MARK)  # type: ignore[untyped-decorator]
def test_no_content_leaks(secret: str) -> None:
    """No string from an action or an observation appears in what is sent."""
    sink = MemoryTransport()

    def make(agent_id: str, agent_name: str) -> Client:
        return Client(agent_id=agent_id, agent_name=agent_name, transport=sink, flush_interval=0.01)

    rec = Recorder(client_factory=make)
    callback = rec.for_conversation("conv", "Agent")
    for event in EVENTS:
        callback(json.loads(json.dumps(event).replace("<content>", secret)))
    acp = rec.for_conversation("conv-acp", "ACPAgent")
    for event in ACP_EVENTS:
        text = json.dumps(event).replace("<content>", secret).replace("missing.txt", secret)
        acp(json.loads(text))
    callback(
        {
            "id": "reject-1",
            "kind": "UserRejectObservation",
            "tool_name": "terminal",
            "tool_call_id": "c",
            "rejection_reason": secret,
            "rejection_source": "user",
        }
    )
    rec.close(2.0)
    assert sink.lines
    assert secret.encode() not in sink.raw


# -- ACP, strict mode, MCP routes ------------------------------------------------


def test_acp_replay(factory: Any, transport: MemoryTransport) -> None:
    rec = recorder(factory)
    callback = rec.for_conversation("conv-acp", "ACPAgent")
    for event in ACP_EVENTS:
        callback(event)
    # An ACP server may repeat its final update: declared once.
    final = next(e for e in ACP_EVENTS if e.get("status") == "completed")
    callback({**final, "id": "another-event-id"})
    rec.flush(2.0)
    acp = [e for e in transport.events if e["data"]["server"] == "openhands:acp"]
    assert [(e["kind"], e["data"]["call_id"]) for e in acp] == [
        ("mcp.call", "acp-call-1"),
        ("mcp.result", "acp-call-1"),
        ("mcp.call", "acp-call-2"),
        ("mcp.result", "acp-call-2"),
    ]
    assert rec.stats.acp_updates == 2
    assert all(e["agent"]["name"] == "OpenHands ACPAgent" for e in acp)
    assert all("duration_ms" in e["data"] for e in acp if e["kind"] == "mcp.result")


def test_acp_event_without_call_id_is_ignored(factory: Any, transport: MemoryTransport) -> None:
    rec = recorder(factory)
    rec.for_conversation("c")({"id": "x", "kind": "ACPToolCallEvent", "status": "completed"})
    assert rec.stats.events_ignored == 1


def test_acp_pending_is_bounded(factory: Any) -> None:
    rec = recorder(factory)
    callback = rec.for_conversation("c")
    for i in range(4100):
        callback(
            {
                "id": f"e{i}",
                "kind": "ACPToolCallEvent",
                "tool_call_id": f"t{i}",
                "status": "pending",
                "timestamp": "2026-12-22T10:00:00+00:00",
            }
        )
    assert len(rec._pending) <= 4096


class FakeState:
    def __init__(self, blocked: dict[str, str] | None = None) -> None:
        self.blocked_actions: dict[str, str] = dict(blocked or {})

    def block_action(self, action_id: str, reason: str) -> None:
        self.blocked_actions[action_id] = reason


class FakeConversation:
    def __init__(self, state: FakeState | None = None, agent: Any = None) -> None:
        self.id = "conv-strict"
        self.state = state
        self.agent = agent


class DownTransport:
    def send(self, batch: list[bytes]) -> None:
        raise TransportError("refused", retryable=True)


def strict_recorder(transport: Any, **kwargs: Any) -> Recorder:
    def make(agent_id: str, agent_name: str) -> Client:
        return Client(
            agent_id=agent_id,
            agent_name=agent_name,
            transport=transport,
            flush_interval=0.01,
            max_retries=0,
        )

    return Recorder(client_factory=make, strict=True, **kwargs)


def action(tool: str = "write_note") -> dict[str, Any]:
    return next(e for e in EVENTS if e["kind"] == "ActionEvent" and e["tool_name"] == tool)


def test_strict_accepted(transport: MemoryTransport) -> None:
    rec = strict_recorder(transport)
    state = FakeState()
    callback = rec.for_conversation()
    callback.attach(FakeConversation(state))
    callback(action())
    assert transport.events[0]["data"]["declared_before_call"] is True
    assert state.blocked_actions == {}
    assert rec.stats.strict_declared == 1
    rec.close(1.0)
    assert len(transport.events) == 1  # sent once, not queued again


def test_strict_refused_blocks(transport: MemoryTransport) -> None:
    errors: list[str] = []
    rec = strict_recorder(DownTransport(), on_error=errors.append)
    state = FakeState()
    callback = rec.for_conversation()
    callback.attach(FakeConversation(state))
    event = action()
    callback(event)
    assert state.blocked_actions == {event["id"]: STRICT_REFUSAL}
    assert rec.stats.strict_refused == 1
    rec.close(0.5)


def test_strict_connector_error_fails_closed(
    transport: MemoryTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = strict_recorder(transport)
    state = FakeState()
    callback = rec.for_conversation()
    callback.attach(FakeConversation(state))

    def broken(*args: Any) -> bool:
        raise RuntimeError("boom")

    monkeypatch.setattr(rec, "_send_now", broken)
    callback(action())
    assert len(state.blocked_actions) == 1
    assert rec.stats.errors == 1
    rec.close(0.5)


def test_strict_without_conversation_is_reported(transport: MemoryTransport) -> None:
    errors: list[str] = []
    rec = strict_recorder(transport, on_error=errors.append)
    callback = rec.for_conversation("c", "Agent")
    callback(action())
    rec.flush(1.0)
    assert rec.stats.strict_unenforced == 1
    assert any("attach" in m for m in errors)
    assert "declared_before_call" not in transport.events[0]["data"]
    rec.close(0.5)


def test_strict_leaves_blocked_exempt_and_unrunnable_actions(transport: MemoryTransport) -> None:
    rec = strict_recorder(transport)
    blocked = action()
    state = FakeState({blocked["id"]: "by a hook"})
    callback = rec.for_conversation()
    callback.attach(FakeConversation(state))
    callback(blocked)
    callback(action("finish"))
    callback(action("no_such_tool"))
    rec.flush(1.0)
    assert rec.stats.strict_declared == 0 and rec.stats.strict_refused == 0
    assert len(transport.events) == 3
    assert not any(e["data"].get("declared_before_call") for e in transport.events)
    rec.close(0.5)


def test_strict_timeout_is_checked() -> None:
    with pytest.raises(ValueError, match="strict_timeout"):
        Recorder(strict_timeout=0)


class FakeExecutor:
    def __init__(self, server_tool_name: str) -> None:
        self.server_tool_name = server_tool_name


class FakeTool:
    def __init__(self, server_tool_name: str) -> None:
        self.executor = FakeExecutor(server_tool_name)


class FakeAgent:
    def __init__(self, mcp_config: Any, tools: dict[str, Any] | None = None) -> None:
        self.mcp_config = mcp_config
        self._tools = tools

    @property
    def tools_map(self) -> dict[str, Any]:
        if self._tools is None:
            raise RuntimeError("Agent not initialized")
        return self._tools


def mcp_action(tool: str) -> dict[str, Any]:
    event = dict(action("lookup"))
    return {**event, "id": f"id-{tool}", "tool_name": tool, "tool_call_id": f"call-{tool}"}


@pytest.mark.parametrize(
    ("agent", "tool", "expected"),
    [
        # The executor says which name the server knows.
        (FakeAgent({"a": {}, "b_x": {}}, {"b_x_y": FakeTool("y")}), "b_x_y", ("b_x", "y", "b_x_y")),
        # Older shape of the configuration, tools not started yet.
        (FakeAgent({"mcpServers": {"notes": {}}}), "lookup", ("notes", "lookup", None)),
        # Several servers, no executor: the longest prefix.
        (FakeAgent({"a": {}, "a_b": {}}), "a_b_c", ("a_b", "c", "a_b_c")),
        # Unknown: the runtime.
        (FakeAgent({"a": {}, "b": {}}), "lookup", ("openhands:runtime", "lookup", None)),
        (FakeAgent(None), "lookup", ("openhands:runtime", "lookup", None)),
    ],
)
def test_mcp_server_from_the_agent(
    factory: Any, transport: MemoryTransport, agent: Any, tool: str, expected: tuple[Any, ...]
) -> None:
    rec = recorder(factory)
    callback = rec.for_conversation("c", agent)
    callback(mcp_action(tool))
    rec.flush(1.0)
    data = transport.events[0]["data"]
    assert (data["server"], data["tool"], data.get("agent_tool")) == expected


def test_mcp_result_without_action_uses_the_agent(factory: Any, transport: MemoryTransport) -> None:
    rec = recorder(factory)
    callback = rec.for_conversation("c")
    callback.attach(FakeConversation(None, FakeAgent({"notes": {}})))
    result = next(
        e for e in EVENTS if e["kind"] == "ObservationEvent" and e["tool_name"] == "lookup"
    )
    callback(result)
    rec.flush(1.0)
    assert transport.events[0]["data"]["server"] == "notes"


def test_mcp_server_names() -> None:
    assert mcp_server_names({"a": {}, "": {}, 3: {}}) == ["a"]
    assert mcp_server_names({"mcpServers": {"x": {}}}) == ["x"]
    assert mcp_server_names({"mcpServers": {"x": {}}, "other": 1}) == ["mcpServers", "other"]
    assert mcp_server_names(None) == []
