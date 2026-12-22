# SPDX-License-Identifier: Apache-2.0
"""A real OpenHands conversation, real tools and a real MCP server, a fake model provider.

No network beyond loopback and no API key: the model is a local fake
OpenAI-compatible server that plays a script of tool calls.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("openhands.sdk")

import litellm

import openhands_undenia
from openhands_undenia import instrument, instrument_from_env, instrumented, uninstrument

from . import scenario
from .conftest import FakeProvider, MemoryTransport, tool_call

SECRETS = (
    scenario.PROMPT,
    scenario.NOTE,
    "ANSWER-MARK-4410",
    "MCP-RESULT-MARK",
    "provider-key-TEST-0001",
    "payroll",
    "alice",
    "salary",
)


@pytest.fixture
def recording(transport: MemoryTransport) -> Iterator[openhands_undenia.Recorder]:
    rec = instrument(transport=transport, flush_interval=0.01)
    yield rec
    uninstrument(timeout=2.0)


def settle(rec: openhands_undenia.Recorder, transport: MemoryTransport, kinds: int) -> None:
    """Wait for LiteLLM's logging thread and the clients' queues."""
    deadline = time.monotonic() + 10
    while True:
        rec.flush(2.0)
        if len({e["kind"] for e in transport.events}) >= kinds or time.monotonic() > deadline:
            return
        time.sleep(0.05)


def wait_count(transport: MemoryTransport, kind: str, count: int) -> list[dict[str, Any]]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        found = [e for e in transport.events if e["kind"] == kind]
        if len(found) >= count:
            return found
        time.sleep(0.05)
    return [e for e in transport.events if e["kind"] == kind]


def assert_no_leak(transport: MemoryTransport) -> None:
    raw = transport.raw
    for secret in SECRETS:
        assert secret.encode() not in raw, secret


def test_full_conversation(
    recording: openhands_undenia.Recorder,
    transport: MemoryTransport,
    provider: FakeProvider,
    tmp_path: Path,
) -> None:
    cid = uuid.uuid4()
    scenario.run(
        provider,
        tmp_path,
        [
            scenario.write_note("call_1", "a.txt"),
            scenario.write_note("call_2", "../escape.txt"),
            {"tool_calls": [tool_call("call_3", "no_such_tool", {"x": 1})]},
            {"tool_calls": [tool_call("call_4", "lookup", {"key": "k1"})]},
            {"tool_calls": [tool_call("call_5", "lookup", {"key": "missing"})]},
            scenario.finish(),
        ],
        mcp=True,
        conversation_id=cid,
    )
    assert (tmp_path / "a.txt").read_text() == scenario.NOTE  # the tool really ran
    assert not (tmp_path.parent / "escape.txt").exists()
    model_calls = len(provider.requests)
    assert model_calls == 6
    requests = wait_count(transport, "llm.request", model_calls)
    responses = wait_count(transport, "llm.response", model_calls)
    recording.flush(2.0)
    events = transport.events
    calls = [e for e in events if e["kind"] == "mcp.call"]
    results = [e for e in events if e["kind"] == "mcp.result"]
    assert len(requests) == len(responses) == model_calls
    assert [c["data"]["tool"] for c in calls] == [
        "write_note",
        "write_note",
        "no_such_tool",
        "lookup",
        "lookup",
        "finish",
    ]
    assert len(results) == len(calls)
    agent = {"id": str(cid), "name": "OpenHands Agent"}
    assert all(e["agent"] == agent for e in events), {e["agent"]["id"] for e in events}
    # MCP tools carry their real server (the one of the agent's MCP config).
    servers = {(c["data"]["tool"], c["data"]["server"]) for c in calls + results}
    assert servers == {
        ("write_note", "openhands:runtime"),
        ("no_such_tool", "openhands:runtime"),
        ("lookup", "notes"),
        ("finish", "openhands:runtime"),
    }
    assert all(c["data"]["conversation_id"] == str(cid) for c in calls + results)
    errors = {r["data"]["call_id"]: r["data"].get("error") for r in results}
    assert errors == {
        "call_1": None,
        "call_2": "tool_error",
        "call_3": "agent_error",
        "call_4": None,
        "call_5": "tool_error",
        "call_finish": None,
    }
    mcp = [c for c in calls if c["data"]["tool"] == "lookup"]
    assert all(c["data"]["tool_kind"] == "mcp" for c in mcp)
    llm = requests + responses
    assert all(e["data"]["via"]["name"] == "litellm" for e in llm)
    assert all(e["data"]["provider"] == "openai" for e in llm)
    # Each action names the model response that asked for it.
    response_ids = {e["data"].get("response_id") for e in responses}
    assert {c["data"]["llm_response_id"] for c in calls} <= response_ids
    assert recording.stats.errors == 0
    assert_no_leak(transport)


def test_streamed_model_calls(
    recording: openhands_undenia.Recorder,
    transport: MemoryTransport,
    provider: FakeProvider,
    tmp_path: Path,
) -> None:
    scenario.run(
        provider, tmp_path, [scenario.write_note("call_1", "s.txt"), scenario.finish()], stream=True
    )
    assert all(r.get("stream") for r in provider.requests)
    responses = wait_count(transport, "llm.response", 2)
    assert len(responses) == 2
    assert all(r["data"].get("stream") is True for r in responses)
    assert all(r["data"]["tokens_out"] == 7 for r in responses)
    assert (tmp_path / "s.txt").exists()
    assert_no_leak(transport)


def test_failed_model_call(
    recording: openhands_undenia.Recorder,
    transport: MemoryTransport,
    provider: FakeProvider,
    tmp_path: Path,
) -> None:
    with pytest.raises(Exception):  # noqa: B017, PT011 - OpenHands' own error type varies
        scenario.run(provider, tmp_path, [400])
    responses = wait_count(transport, "llm.response", 1)
    assert responses, transport.events
    assert responses[0]["data"]["error"]
    assert responses[0]["data"]["error_code"] == "400"
    assert_no_leak(transport)


def test_parallel_conversations_keep_their_agent(
    recording: openhands_undenia.Recorder, transport: MemoryTransport, tmp_path: Path
) -> None:
    ids = [uuid.uuid4(), uuid.uuid4()]
    providers = [FakeProvider(), FakeProvider()]

    def one(i: int) -> None:
        providers[i].start()
        workspace = tmp_path / str(i)
        workspace.mkdir()
        scenario.run(
            providers[i],
            workspace,
            [scenario.write_note(f"call_{i}", "p.txt"), scenario.finish()],
            conversation_id=ids[i],
        )
        providers[i].stop()

    threads = [threading.Thread(target=one, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    wait_count(transport, "llm.response", 4)
    recording.flush(2.0)
    for cid in ids:
        mine = [e for e in transport.events if e["agent"]["id"] == str(cid)]
        assert sorted(e["kind"] for e in mine) == sorted(
            ["llm.request", "llm.response"] * 2 + ["mcp.call", "mcp.result"] * 2
        )


def test_manual_attach(transport: MemoryTransport, provider: FakeProvider, tmp_path: Path) -> None:
    rec = instrument(transport=transport, flush_interval=0.01, auto_attach=False, record_llm=False)
    try:
        cid = uuid.uuid4()
        callback = rec.for_conversation(cid, "Agent")
        scenario.run(
            provider,
            tmp_path,
            [scenario.write_note("call_1", "m.txt"), scenario.finish()],
            callbacks=[callback],
            conversation_id=cid,
        )
        rec.flush(2.0)
        kinds = [e["kind"] for e in transport.events]
        assert kinds == ["mcp.call", "mcp.result"] * 2
        assert {e["agent"]["id"] for e in transport.events} == {str(cid)}
    finally:
        uninstrument(timeout=2.0)


def test_user_rejection_object(
    recording: openhands_undenia.Recorder, transport: MemoryTransport
) -> None:
    from openhands.sdk.event import UserRejectObservation

    event = UserRejectObservation(
        tool_name="terminal",
        tool_call_id="call_9",
        action_id="action-9",
        rejection_reason="REJECT-MARK no",
    )
    recording.for_conversation("conv-r", "Agent")(event)
    recording.flush(2.0)
    [result] = transport.events
    assert result["kind"] == "mcp.result"
    assert result["data"]["error"] == "rejected"
    assert b"REJECT-MARK" not in transport.raw


def test_undenia_down_does_not_break_or_slow_openhands(
    provider: FakeProvider, tmp_path: Path
) -> None:
    script: list[dict[str, Any] | int] = [scenario.write_note("call_1", "d.txt"), scenario.finish()]
    start = time.monotonic()
    scenario.run(provider, tmp_path / "base", list(script))
    baseline = time.monotonic() - start
    errors: list[str] = []
    rec = instrument("unix:///nonexistent/undenia.sock", on_error=errors.append)
    try:
        start = time.monotonic()
        scenario.run(provider, tmp_path / "down", list(script))
        elapsed = time.monotonic() - start
        assert (tmp_path / "down" / "d.txt").exists()
        assert elapsed < baseline + 3.0
    finally:
        uninstrument(timeout=0.5)
    assert rec.stats.events_recorded >= 4


def test_instrument_is_idempotent_and_reversible(transport: MemoryTransport) -> None:
    from openhands.sdk.conversation.impl.local_conversation import LocalConversation

    original = LocalConversation.__init__
    before = list(litellm.callbacks)
    rec = instrument(transport=transport)
    try:
        assert instrumented() is rec
        assert instrument() is rec
        assert LocalConversation.__init__ is not original
        assert rec.llm_logger in litellm.callbacks
    finally:
        assert uninstrument(timeout=1.0)
    assert LocalConversation.__init__ is original
    assert litellm.callbacks == before
    assert instrumented() is None
    assert uninstrument() is True  # nothing to undo


def test_instrument_from_env(transport: MemoryTransport) -> None:
    rec = instrument_from_env(
        {
            "UNDENIA_ENDPOINT": "unix:///nonexistent/undenia.sock",
            "UNDENIA_OPENHANDS_AGENT_ID": "nightly-bot",
            "UNDENIA_OPENHANDS_LLM": "false",
            "UNDENIA_OPENHANDS_AUTO_ATTACH": "no",
        }
    )
    try:
        assert rec.llm_logger is None
        assert rec.identity("conv") == ("nightly-bot", "OpenHands")
    finally:
        uninstrument(timeout=0.5)
    rec = instrument_from_env({"UNDENIA_OPENHANDS_LLM": "maybe"})
    try:
        assert rec.llm_logger is not None
    finally:
        uninstrument(timeout=0.5)


def test_agent_server_launcher(monkeypatch: pytest.MonkeyPatch) -> None:
    import runpy

    from openhands_undenia import agent_server

    ran: list[str] = []
    monkeypatch.setenv("UNDENIA_ENDPOINT", "unix:///nonexistent/undenia.sock")
    monkeypatch.setattr(runpy, "run_module", lambda name, **_: ran.append(name))
    try:
        agent_server.main()
        assert ran == ["openhands.agent_server"]
        assert instrumented() is not None
    finally:
        uninstrument(timeout=0.5)


def test_auto_module(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib
    import sys

    monkeypatch.setenv("UNDENIA_ENDPOINT", "unix:///nonexistent/undenia.sock")
    sys.modules.pop("openhands_undenia.auto", None)
    try:
        auto = importlib.import_module("openhands_undenia.auto")
        assert instrumented() is auto.recorder
    finally:
        uninstrument(timeout=0.5)


def test_attach_failure_never_breaks_a_conversation(
    recording: openhands_undenia.Recorder,
    provider: FakeProvider,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("broken")

    monkeypatch.setattr(recording, "for_conversation", broken)
    scenario.run(provider, tmp_path, [scenario.finish()])
    assert recording.stats.errors >= 1
