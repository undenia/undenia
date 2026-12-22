# SPDX-License-Identifier: Apache-2.0
"""Strict mode, MCP server names and ACP tool calls, with the real OpenHands SDK.

A real conversation against the fake model provider (and, for ACP, a real
``ACPAgent`` talking to the fake ACP server of ``tests/acp_server.py``).
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("openhands.sdk")

from undenia.client import TransportError

import openhands_undenia
from openhands_undenia import STRICT_REFUSAL, instrument, uninstrument

from . import acp_server, scenario
from .conftest import FakeProvider, MemoryTransport, tool_call


class DownTransport:
    """The gateway is down: every send fails."""

    def __init__(self) -> None:
        self.attempts = 0

    def send(self, batch: list[bytes]) -> None:
        self.attempts += 1
        raise TransportError("connection refused", retryable=True)


class SlowTransport(MemoryTransport):
    """Accepts events, but only after a delay longer than the strict timeout."""

    def send(self, batch: list[bytes]) -> None:
        time.sleep(1.5)
        super().send(batch)


def kinds(transport: MemoryTransport, kind: str) -> list[dict[str, Any]]:
    return [e for e in transport.events if e["kind"] == kind]


def tool_messages(provider: FakeProvider) -> list[str]:
    """The tool results the agent sent back to the model, as text."""
    out = []
    for request in provider.requests:
        for message in request.get("messages", []):
            if message.get("role") == "tool":
                out.append(json.dumps(message.get("content")))
    return out


@pytest.fixture
def no_instrumentation() -> Iterator[None]:
    yield
    uninstrument(timeout=1.0)


# -- strict mode -------------------------------------------------------------


def test_strict_gateway_down_blocks_the_action(
    provider: FakeProvider, tmp_path: Path, no_instrumentation: None
) -> None:
    down = DownTransport()
    errors: list[str] = []
    rec = instrument(
        transport=down,
        strict=True,
        strict_timeout=1.0,
        record_llm=False,
        on_error=errors.append,
        max_retries=0,
    )
    started = time.monotonic()
    scenario.run(provider, tmp_path, [scenario.write_note("call_1", "a.txt"), scenario.finish()])
    elapsed = time.monotonic() - started
    assert not (tmp_path / "a.txt").exists(), "the action ran without evidence"
    stats = rec.stats
    # The note was refused; `finish` acts on nothing and is never gated.
    assert stats.strict_refused == 1
    assert stats.strict_declared == 0
    assert any("strict mode" in m for m in tool_messages(provider))
    assert STRICT_REFUSAL.split(" (")[0] in "".join(tool_messages(provider))
    assert elapsed < 20


def test_strict_gateway_up_allows_and_records_once(
    transport: MemoryTransport, provider: FakeProvider, tmp_path: Path, no_instrumentation: None
) -> None:
    rec = instrument(transport=transport, strict=True, record_llm=False, flush_interval=0.01)
    scenario.run(
        provider,
        tmp_path,
        [
            scenario.write_note("call_1", "a.txt"),
            {"tool_calls": [tool_call("call_2", "no_such_tool", {"x": 1})]},
            scenario.finish(),
        ],
    )
    assert (tmp_path / "a.txt").read_text() == scenario.NOTE
    rec.flush(2.0)
    calls = kinds(transport, "mcp.call")
    results = kinds(transport, "mcp.result")
    assert [c["data"]["call_id"] for c in calls] == ["call_1", "call_2", "call_finish"]
    assert len(results) == 3
    before = {c["data"]["call_id"]: c["data"].get("declared_before_call") for c in calls}
    # A call that cannot run (unknown tool) needs no gate: it is declared as usual.
    # Neither does `finish`, which acts on nothing.
    assert before == {"call_1": True, "call_2": None, "call_finish": None}
    stats = rec.stats
    assert stats.strict_declared == 1 and stats.strict_refused == 0
    assert stats.errors == 0


def test_strict_slow_gateway_blocks(
    provider: FakeProvider, tmp_path: Path, no_instrumentation: None
) -> None:
    slow = SlowTransport()
    rec = instrument(transport=slow, strict=True, strict_timeout=0.3, record_llm=False)
    scenario.run(provider, tmp_path, [scenario.write_note("call_1", "a.txt"), scenario.finish()])
    assert not (tmp_path / "a.txt").exists()
    assert rec.stats.strict_refused == 1


def test_strict_respects_a_block_by_another_hook(
    transport: MemoryTransport, provider: FakeProvider, tmp_path: Path, no_instrumentation: None
) -> None:
    from openhands.sdk import Conversation
    from openhands.sdk.hooks import HookConfig

    rec = instrument(transport=transport, strict=True, record_llm=False, flush_interval=0.01)
    hook = tmp_path / "deny.sh"
    hook.write_text('#!/bin/sh\necho \'{"decision": "deny", "reason": "no notes"}\'\nexit 2\n')
    hook.chmod(0o755)
    config = HookConfig.model_validate(
        {"pre_tool_use": [{"matcher": "write_note", "hooks": [{"command": str(hook)}]}]}
    )
    provider.script.extend([scenario.write_note("call_1", "a.txt"), scenario.finish()])
    agent = scenario.build_agent(provider)
    conversation = Conversation(
        agent=agent, workspace=str(tmp_path), visualizer=None, hook_config=config
    )
    try:
        conversation.send_message(scenario.PROMPT)
        conversation.run()
    finally:
        conversation.close()
    assert not (tmp_path / "a.txt").exists()
    rec.flush(2.0)
    calls = {c["data"]["call_id"]: c["data"] for c in kinds(transport, "mcp.call")}
    results = {r["data"]["call_id"]: r["data"] for r in kinds(transport, "mcp.result")}
    # Blocked by the user's hook: recorded through the queue, no strict gate.
    assert "declared_before_call" not in calls["call_1"]
    assert results["call_1"]["error"] == "rejected"
    assert results["call_1"]["rejection_source"] == "hook"
    assert rec.stats.strict_refused == 0


def test_strict_from_env(transport: MemoryTransport, no_instrumentation: None) -> None:
    from openhands_undenia import instrument_from_env

    rec = instrument_from_env(
        {
            "UNDENIA_OPENHANDS_STRICT": "true",
            "UNDENIA_OPENHANDS_STRICT_TIMEOUT": "0.5",
            "UNDENIA_OPENHANDS_LLM": "false",
        }
    )
    assert rec.strict
    assert rec._strict_timeout == 0.5


# -- MCP server names ---------------------------------------------------------


def test_mcp_server_names_with_several_servers(
    transport: MemoryTransport, provider: FakeProvider, tmp_path: Path, no_instrumentation: None
) -> None:
    rec = instrument(transport=transport, record_llm=False, flush_interval=0.01)
    scenario.run(
        provider,
        tmp_path,
        [
            {"tool_calls": [tool_call("call_1", "notes_lookup", {"key": "k1"})]},
            {"tool_calls": [tool_call("call_2", "archive_lookup", {"key": "missing"})]},
            scenario.finish(),
        ],
        mcp=["notes", "archive"],
    )
    rec.flush(2.0)
    events = kinds(transport, "mcp.call") + kinds(transport, "mcp.result")
    routes = sorted(
        {(e["data"]["server"], e["data"]["tool"], e["data"].get("agent_tool")) for e in events}
    )
    assert routes == [
        ("archive", "lookup", "archive_lookup"),
        ("notes", "lookup", "notes_lookup"),
        ("openhands:runtime", "finish", None),
    ]
    assert rec.stats.errors == 0


# -- ACP ----------------------------------------------------------------------


def test_acp_tool_calls_final_state(
    transport: MemoryTransport, tmp_path: Path, no_instrumentation: None
) -> None:
    rec = instrument(transport=transport, record_llm=False, flush_interval=0.01)
    cid = uuid.uuid4()
    scenario.run_acp(tmp_path, conversation_id=cid)
    rec.flush(2.0)
    acp = [e for e in transport.events if e["data"]["server"] == "openhands:acp"]
    assert [(e["kind"], e["data"]["call_id"]) for e in acp] == [
        ("mcp.call", "acp-call-1"),
        ("mcp.result", "acp-call-1"),
        ("mcp.call", "acp-call-2"),
        ("mcp.result", "acp-call-2"),
    ]
    by = {(e["kind"], e["data"]["call_id"]): e["data"] for e in acp}
    assert by[("mcp.call", "acp-call-1")]["tool"] == "execute"
    assert by[("mcp.result", "acp-call-2")]["tool"] == "read"
    assert by[("mcp.result", "acp-call-2")]["error"] == "tool_error"
    assert "error" not in by[("mcp.result", "acp-call-1")]
    assert by[("mcp.result", "acp-call-1")]["acp_status"] == "completed"
    assert all(e["data"]["tool_kind"] == "acp" for e in acp)
    assert all(e["agent"]["id"] == str(cid) for e in acp)
    assert all(e["agent"]["name"] == "OpenHands ACPAgent" for e in acp)
    assert "started_at" in by[("mcp.call", "acp-call-1")]
    assert rec.stats.acp_updates == 2
    raw = transport.raw
    for secret in (acp_server.INPUT_MARK, acp_server.OUTPUT_MARK, acp_server.TITLE_MARK):
        assert secret.encode() not in raw
    assert b"notes.txt" not in raw and b"missing.txt" not in raw
    # The ACP agent's own finish action is an ordinary action.
    finish = [e for e in transport.events if e["data"]["tool"] == "finish"]
    assert len(finish) == 2


def test_acp_in_parallel_threads_keep_calls_apart(
    transport: MemoryTransport, tmp_path: Path, no_instrumentation: None
) -> None:
    rec = instrument(transport=transport, record_llm=False, flush_interval=0.01)
    ids = [uuid.uuid4(), uuid.uuid4()]
    threads = [
        threading.Thread(
            target=scenario.run_acp, args=(tmp_path / str(i),), kwargs={"conversation_id": c}
        )
        for i, c in enumerate(ids)
    ]
    for i, t in enumerate(threads):
        (tmp_path / str(i)).mkdir()
        t.start()
    for t in threads:
        t.join(60)
    rec.flush(2.0)
    acp = [e for e in transport.events if e["data"]["server"] == "openhands:acp"]
    assert len(acp) == 8
    for cid in ids:
        mine = [e for e in acp if e["agent"]["id"] == str(cid)]
        assert len(mine) == 4


def test_recorder_type_is_exported() -> None:
    assert openhands_undenia.ACP_SERVER == "openhands:acp"
