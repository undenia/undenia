# SPDX-License-Identifier: Apache-2.0
"""The callback on calls recorded from the lowest and the newest DSPy tested."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dspy.utils.callback import ACTIVE_CALL_ID

from dspy_undenia import UndeniaCallback

from .conftest import MemoryTransport
from .test_integration import SECRETS

RECORDINGS = sorted((Path(__file__).parent / "fixtures").glob("dspy-*.json"))


def replay(callback: UndeniaCallback, records: list[dict[str, Any]]) -> None:
    instances: dict[str, Any] = {}
    for r in records:
        handler = getattr(callback, f"on_{r['kind']}_{r['event']}")
        if r["event"] == "start":
            instance = type(r["class"], (SimpleNamespace,), {})(**r["attributes"], history=[])
            instances[r["id"]] = instance
            token = ACTIVE_CALL_ID.set(r["parent"])
            handler(r["id"], instance, r["inputs"])
            ACTIVE_CALL_ID.reset(token)
            continue
        if r.get("history"):
            response = SimpleNamespace(cache_hit=r["cache_hit"])
            entry = {**r["history"], "outputs": r["outputs"], "response": response}
            instances[r["id"]].history.append(entry)
        error = type(r["error"], (Exception,), {})("robert") if r["error"] else None
        handler(r["id"], r["outputs"], error)


@pytest.mark.parametrize("path", RECORDINGS, ids=lambda p: p.stem)
def test_recorded_calls(path: Path, factory: Any, transport: MemoryTransport) -> None:
    recorded = json.loads(path.read_text())["scenarios"]
    callback = UndeniaCallback(client_factory=factory)
    events: dict[str, list[dict[str, Any]]] = {}
    for name, records in recorded.items():
        transport.lines.clear()
        replay(callback, records)
        assert callback.flush()
        events[name] = transport.events
        for secret in SECRETS:
            assert secret.encode() not in transport.raw
    assert callback.stats.errors == 0
    kinds = {name: [e["kind"] for e in found] for name, found in events.items()}
    llm, tool = ["llm.request", "llm.response"], ["mcp.call", "mcp.result"]
    assert kinds["model_call"] == kinds["cached_model_call"] == kinds["failed_model_call"] == llm
    assert kinds["failed_tool_call"] == tool
    assert kinds["agent"][:8] == [*llm, *tool, *llm, *tool]

    answer, cached = events["model_call"][1], events["cached_model_call"][1]
    assert answer["agent"]["id"] == "PayrollReview"
    assert (answer["data"]["model"], answer["data"]["tokens_out"]) == ("fake-model-2026", 7)
    assert "cached" not in answer["data"]
    assert (cached["data"]["cached"], cached["data"]["tokens_out"]) == (True, 0)
    assert events["failed_model_call"][1]["data"]["status"] == "error"
    assert events["failed_tool_call"][1]["data"]["error"] == "ValueError"
    # The same arguments give the same hash in both releases.
    [call] = [e for e in events["agent"] if e["data"].get("tool") == "lookup"][:1]
    assert call["data"]["args_sha256"] == "wKmMy219DMKuwQL-oL4JTcNPQgUsXbiHOv6KZNBGAdM"


def test_both_ends_are_recorded() -> None:
    assert len(RECORDINGS) == 2
