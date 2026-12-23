# SPDX-License-Identifier: Apache-2.0
"""The processor: identity, handoffs, guardrails, failure isolation (recorded spans)."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from agents.tracing import span_data as sd
from undenia.client import Client, TransportError

import openai_agents_undenia
from openai_agents_undenia import UndeniaTracingProcessor, processor_from_env

from .conftest import MemoryTransport
from .spans import FakeTrace, RecordedSpan, replay


def test_replayed_run_names_agents_and_carries_handoff(
    processor: UndeniaTracingProcessor, transport: MemoryTransport
) -> None:
    replay(processor, "responses_tool")
    # flush() returns once every queued batch was handed to the transport.
    assert processor.flush()
    events = transport.events
    # Each agent has its own client (and sending thread): order holds per agent.
    triage = [e for e in events if e["agent"]["id"] == "Triage"]
    specialist = [e for e in events if e["agent"]["id"] == "Weather specialist"]
    assert [e["kind"] for e in triage] == ["llm.request", "llm.response"]
    assert [e["kind"] for e in specialist] == [
        "llm.request",
        "llm.response",
        "mcp.call",
        "mcp.result",
        "llm.request",
        "llm.response",
    ]
    assert all(e["type"] == "declared" for e in events)
    # The guardrail ran in Triage's first turn, before its model call ended.
    assert triage[0]["data"]["guardrails"] == ["polite"]
    assert "guardrail_triggered" not in triage[0]["data"]
    # The handoff is carried by the next pair, the specialist's first call.
    second = specialist[0]["data"]
    assert second["handoff_from"] == "Triage"
    assert second["handoff_to"] == "Weather specialist"
    assert "handoff_from" not in specialist[2]["data"]
    stats = processor.stats
    assert stats.spans_recorded == 4
    assert stats.spans_ignored == 6  # turns, agents, task
    assert stats.clients == 2
    assert stats.errors == 0
    assert stats.sent == 8


def test_state_is_released_at_trace_end(processor: UndeniaTracingProcessor) -> None:
    replay(processor, "mcp")
    assert processor._spans == {}
    assert processor._traces == {}


def test_workflow_and_default_identity(factory: Any, transport: MemoryTransport) -> None:
    proc = UndeniaTracingProcessor(client_factory=factory, agent_from=["workflow"])
    replay(proc, "chat_stream")
    assert proc.flush()
    events = transport.events
    assert len(events) == 8
    assert {e["agent"]["id"] for e in events} == {"weather-desk"}
    proc.close()

    other = MemoryTransport()

    def make(agent_id: str, agent_name: str) -> Client:
        return Client(agent_id=agent_id, agent_name=agent_name, transport=other)

    proc = UndeniaTracingProcessor(client_factory=make, agent_from=[], default_agent_id="fallback")
    span = RecordedSpan(sd.FunctionSpanData("f", "{}", "ok"), "t", "s", None, None, None)
    proc.on_span_end(span)  # never started, unknown trace
    proc.close()
    assert [e["agent"]["id"] for e in other.events] == ["fallback", "fallback"]


def test_guardrail_tripwire_is_declared_as_denied_approval(
    processor: UndeniaTracingProcessor, transport: MemoryTransport
) -> None:
    trace = FakeTrace("trace_1", "desk")
    agent = RecordedSpan(sd.AgentSpanData(name="Triage"), "trace_1", "a", None, None, None)
    guard = RecordedSpan(
        sd.GuardrailSpanData("no_pii", triggered=True), "trace_1", "g", "a", None, None
    )
    gen = RecordedSpan(
        sd.GenerationSpanData(input=[], output=None, model="m"),
        "trace_1",
        "m",
        "a",
        None,
        None,
        error={"message": "Error getting response", "data": None},
    )
    processor.on_trace_start(trace)
    for span in (agent, guard, gen):
        processor.on_span_start(span)
    processor.on_span_end(guard)
    processor.on_span_end(gen)
    processor.on_span_end(agent)
    processor.on_trace_end(trace)
    assert processor.flush()
    events = transport.events
    assert [e["kind"] for e in events] == ["approval.decided", "llm.request", "llm.response"]
    approval = events[0]
    assert approval["agent"]["id"] == "Triage"
    assert approval["data"]["decision"] == "denied"
    assert approval["data"]["approver"] == "guardrail:no_pii"
    assert events[1]["data"]["guardrail_triggered"] == ["no_pii"]
    assert events[2]["data"]["error"] == "Error getting response"
    assert processor.stats.guardrails_denied == 1


def test_guardrail_approvals_can_be_turned_off(factory: Any, transport: MemoryTransport) -> None:
    proc = UndeniaTracingProcessor(client_factory=factory, guardrail_approvals=False)
    trace = FakeTrace("t", None)
    proc.on_trace_start(trace)
    guard = RecordedSpan(sd.GuardrailSpanData("g", triggered=True), "t", "g", None, None, None)
    proc.on_span_start(guard)
    proc.on_span_end(guard)
    proc.on_trace_end(trace)
    proc.close()
    assert transport.events == []


def test_unnamed_handoffs_and_guardrails_are_skipped(processor: UndeniaTracingProcessor) -> None:
    trace = FakeTrace("t", None)
    processor.on_trace_start(trace)
    processor.on_span_end(RecordedSpan(sd.HandoffSpanData(None, ""), "t", "h", None, None, None))
    processor.on_span_end(RecordedSpan(sd.GuardrailSpanData(""), "t", "g", None, None, None))
    for i in range(40):
        processor.on_span_end(
            RecordedSpan(sd.GuardrailSpanData(f"g{i}", True), "t", "g", None, None, None)
        )
    pending = processor._traces["t"].pending
    assert "handoff_from" not in pending
    assert len(pending["guardrails"]) == 32 and len(pending["guardrail_triggered"]) == 32
    # A guardrail outside a known trace is ignored.
    processor.on_span_end(RecordedSpan(sd.GuardrailSpanData("x"), "other", "g", None, None, None))
    processor.on_trace_end(trace)


def test_a_broken_client_factory_never_reaches_the_agent() -> None:
    messages: list[str] = []

    def broken(agent_id: str, agent_name: str) -> Client:
        raise RuntimeError("cannot build")

    proc = UndeniaTracingProcessor(client_factory=broken, on_error=messages.append)
    replay(proc, "responses_tool")
    assert proc.stats.errors == 4
    assert messages == ["openai-agents-undenia: RuntimeError"] * 4


def test_a_broken_on_error_callback_is_ignored() -> None:
    def broken(agent_id: str, agent_name: str) -> Client:
        raise RuntimeError("cannot build")

    def bad_callback(message: str) -> None:
        raise ValueError(message)

    proc = UndeniaTracingProcessor(client_factory=broken, on_error=bad_callback)
    replay(proc, "chat_broken_tool")
    assert proc.stats.errors == 4


def test_odd_spans_and_traces_never_raise(processor: UndeniaTracingProcessor) -> None:
    class Broken:
        @property
        def trace_id(self) -> str:
            raise RuntimeError("x")

        span_id = "s"
        parent_id = None
        span_data = None

    processor.on_trace_start(Broken())
    processor.on_trace_end(Broken())
    processor.on_span_start(object())
    processor.on_span_end(Broken())
    assert processor.stats.errors == 4


class Unreachable:
    """Undenia down: each send hangs until ``release`` is set, then fails."""

    def __init__(self) -> None:
        self.release = threading.Event()

    def send(self, batch: list[bytes]) -> None:
        self.release.wait()
        raise TransportError("down", retryable=False)


def test_undenia_down_does_not_slow_the_agent_and_drops_are_chained() -> None:
    down = Unreachable()
    kept = MemoryTransport()
    transports: list[Any] = [down]

    def make(agent_id: str, agent_name: str) -> Client:
        return Client(
            agent_id=agent_id,
            agent_name=agent_name,
            transport=transports[0],
            flush_interval=0.01,
            max_retries=0,
        )

    proc = UndeniaTracingProcessor(client_factory=make)
    try:
        # Every send hangs: the run still completes, so nothing waits on Undenia.
        replay(proc, "responses_tool")
        assert proc.stats.queued == 8
    finally:
        down.release.set()
    assert proc.flush(5.0)
    assert proc.stats.rejected + proc.stats.dropped_after_retries == 8
    proc.close()
    transports[0] = kept
    replay(proc, "responses_failed")
    assert proc.flush(5.0)
    events = kept.events
    assert events and all(e["data"]["connector_dropped"] == 8 for e in events)
    proc.close()


def test_queue_full_drops_newest_and_counts(transport: MemoryTransport) -> None:
    gate = threading.Event()

    class Slow(MemoryTransport):
        def send(self, batch: list[bytes]) -> None:
            gate.wait()
            super().send(batch)

    slow = Slow()

    def make(agent_id: str, agent_name: str) -> Client:
        return Client(agent_id=agent_id, agent_name=agent_name, transport=slow, queue_size=1)

    proc = UndeniaTracingProcessor(client_factory=make)
    try:
        # The first send blocks, so the one-slot queue overflows whatever the
        # sending thread's timing.
        replay(proc, "chat_stream")
        assert proc.stats.dropped_queue_full > 0
    finally:
        gate.set()
    proc.close()


def test_least_recently_used_client_is_retired(transport: MemoryTransport, factory: Any) -> None:
    proc = UndeniaTracingProcessor(client_factory=factory, max_clients=1)
    replay(proc, "responses_tool")  # Triage, then Weather specialist: Triage is evicted
    stats = proc.stats
    assert stats.clients == 1
    # The evicted client is closed on a background thread; until it is done,
    # its events are still counted, whatever that thread's progress.
    assert stats.queued == 8
    # close() waits for the retiring client too: its events are all sent.
    assert proc.close()
    stats = proc.stats
    assert stats.clients == 0
    assert stats.queued == 8
    assert stats.sent == 8
    assert sorted({e["agent"]["id"] for e in transport.events}) == ["Triage", "Weather specialist"]
    assert len(transport.events) == 8


def test_retiring_client_is_counted_once(transport: MemoryTransport, factory: Any) -> None:
    """The retiring thread and close() both finish the evicted client: counted once."""
    proc = UndeniaTracingProcessor(client_factory=factory, max_clients=1)
    first = proc._client("a", "A")
    first.emit("llm.request", {"request_id": "r"})
    proc._client("b", "B")  # evicts "a"
    proc._retire(first)  # as the background thread does; idempotent with close()
    assert proc.flush()
    assert proc.close()
    stats = proc.stats
    assert stats.queued == 1
    assert stats.sent == 1


def test_shutdown_and_force_flush(
    processor: UndeniaTracingProcessor, transport: MemoryTransport
) -> None:
    replay(processor, "responses_failed")
    processor.force_flush()
    assert len(transport.events) == 2
    processor.shutdown()
    assert processor.stats.clients == 0
    assert processor.flush() is True


def test_options_are_checked() -> None:
    with pytest.raises(ValueError, match="unknown agent sources"):
        UndeniaTracingProcessor(agent_from=["team"])
    with pytest.raises(ValueError, match="default_agent_id"):
        UndeniaTracingProcessor(default_agent_id="")
    with pytest.raises(ValueError, match="max_clients"):
        UndeniaTracingProcessor(max_clients=0)


def test_default_factory_uses_endpoint_and_token(tmp_path: Any) -> None:
    proc = UndeniaTracingProcessor(f"unix://{tmp_path}/none.sock", token="t", queue_size=5)  # noqa: S106 - not a secret
    client = proc._client("a", "A")
    assert client.agent == {"id": "a", "name": "A"}
    proc.close(timeout=0.5)


def test_processor_from_env() -> None:
    proc = processor_from_env(
        {
            "UNDENIA_ENDPOINT": "unix:///nonexistent.sock",
            "UNDENIA_OPENAI_AGENTS_AGENT_FROM": "workflow, agent",
            "UNDENIA_OPENAI_AGENTS_DEFAULT_AGENT": "desk",
        }
    )
    assert proc._agent_from == ("workflow", "agent")
    assert proc._default_agent_id == "desk"
    assert processor_from_env({})._agent_from == ("agent", "workflow")


def test_install_adds_or_replaces(monkeypatch: pytest.MonkeyPatch, factory: Any) -> None:
    import agents

    calls: list[tuple[str, Any]] = []
    monkeypatch.setattr(agents, "add_trace_processor", lambda p: calls.append(("add", p)))
    monkeypatch.setattr(agents, "set_trace_processors", lambda ps: calls.append(("set", ps)))
    mine = UndeniaTracingProcessor(client_factory=factory)
    assert openai_agents_undenia.install(mine) is mine
    assert openai_agents_undenia.install(mine, exclusive=True) is mine
    built = openai_agents_undenia.install(client_factory=factory)
    monkeypatch.setenv("UNDENIA_OPENAI_AGENTS_DEFAULT_AGENT", "from-env")
    from_env = openai_agents_undenia.install()
    assert calls == [("add", mine), ("set", [mine]), ("add", built), ("add", from_env)]
    assert from_env._default_agent_id == "from-env"
    from_env.close(timeout=0.1)
