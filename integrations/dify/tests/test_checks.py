# SPDX-License-Identifier: Apache-2.0
"""The export checks, on the export recorded by the local end-to-end run."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import Any

import pytest

from checks import (
    Expectations,
    ExportCheckError,
    check_export,
    count_leaks,
    is_digest,
    parse_events,
)

E2E = Expectations(
    agent="dify-e2e",
    min_model_calls=4,
    mcp_server=None,
    declared_agent="dify-e2e-app",
    declared_services=("dify-e2e-app",),
    declared_tools=("echo", "tool_explode"),
    declared_failed_tool="tool_explode",
)
DIGEST = "A" * 43


def dump(events: list[dict[str, Any]]) -> bytes:
    return b"\n".join(json.dumps(e).encode() for e in events) + b"\n"


def test_recorded_export_passes(export_raw: bytes) -> None:
    done = check_export(export_raw, E2E)
    assert "streamed model calls recorded" in done
    assert "failed tool span declared with an error (tool_explode)" in done


def test_parse_events_skips_checkpoints_and_blank_lines() -> None:
    raw = b'{"type":"checkpoint"}\n\n{"kind":"llm.request","data":{}}\n'
    assert parse_events(raw) == [{"kind": "llm.request", "data": {}}]


def test_is_digest() -> None:
    assert is_digest(DIGEST)
    assert not is_digest("A" * 42)
    assert not is_digest("+" * 43)
    assert not is_digest(None)


def test_count_leaks_counts_only() -> None:
    assert count_leaks(b"abc secret def", ["secret", "absent", ""]) == 1


def _mutate(
    events: list[dict[str, Any]], kind: str, fn: Callable[[dict[str, Any]], None], declared: bool
) -> None:
    for e in events:
        if e["kind"] == kind and (e["data"].get("source") == "declared") == declared:
            fn(e)


def _rename_apps(events: list[dict[str, Any]]) -> None:
    for e in events:
        if e["data"].get("source") == "declared":
            e["data"]["declared_agent_id"] = "x"


def _drop_declared_llm(events: list[dict[str, Any]]) -> None:
    events[:] = [
        e
        for e in events
        if not (e["kind"].startswith("llm.") and e["data"].get("source") == "declared")
    ]


MUTATIONS: list[tuple[str, Callable[[list[dict[str, Any]]], None], str]] = [
    ("empty", lambda ev: ev.clear(), "holds events"),
    (
        "wrong agent",
        lambda ev: _mutate(ev, "llm.request", lambda e: e["agent"].update(id="x"), False),
        "workspace token",
    ),
    (
        "unpaired",
        lambda ev: ev.remove(next(e for e in ev if e["kind"] == "llm.response")),
        "pairs",
    ),
    (
        "stored body",
        lambda ev: _mutate(ev, "llm.request", lambda e: e["data"].update(body_stored=True), False),
        "hash only",
    ),
    (
        "other route",
        lambda ev: _mutate(
            ev, "llm.request", lambda e: e["data"].update(endpoint="/v1/responses"), False
        ),
        "Chat Completions",
    ),
    (
        "no stream",
        lambda ev: _mutate(ev, "llm.request", lambda e: e["data"].update(stream=False), False),
        "streamed",
    ),
    (
        "no failure",
        lambda ev: _mutate(ev, "llm.response", lambda e: e["data"].update(status=200), False),
        "failed model call",
    ),
    (
        "declared by another token",
        lambda ev: _mutate(ev, "mcp.call", lambda e: e["agent"].update(id="x"), True),
        "traces' token",
    ),
    (
        "unnamed app",
        _rename_apps,
        "named by declared_agent_id",
    ),
    (
        "other via",
        lambda ev: _mutate(ev, "mcp.call", lambda e: e["data"].update(via={"name": "y"}), True),
        "via =",
    ),
    (
        "no declared llm",
        _drop_declared_llm,
        "LLM spans",
    ),
    (
        "missing tool",
        lambda ev: _mutate(ev, "mcp.call", lambda e: e["data"].update(tool="other"), True),
        "tool spans",
    ),
    (
        "remote server",
        lambda ev: _mutate(ev, "mcp.result", lambda e: e["data"].update(server="notes"), True),
        ":local",
    ),
    (
        "failure lost",
        lambda ev: _mutate(ev, "mcp.result", lambda e: e["data"].pop("error", None), True),
        "with an error",
    ),
    (
        "no content",
        lambda ev: _mutate(ev, "mcp.call", lambda e: e["data"].update(args_missing=True), True),
        "hash Dify's content",
    ),
]


@pytest.mark.parametrize(("name", "mutation", "message"), MUTATIONS, ids=[m[0] for m in MUTATIONS])
def test_mutations_are_caught(
    export_raw: bytes, name: str, mutation: Callable[[list[dict[str, Any]]], None], message: str
) -> None:
    events = copy.deepcopy(parse_events(export_raw))
    mutation(events)
    with pytest.raises(ExportCheckError, match=message):
        check_export(dump(events), E2E)


def test_declared_events_without_traces_configured(export_raw: bytes) -> None:
    with pytest.raises(ExportCheckError, match="no declared event"):
        check_export(export_raw, Expectations(agent="dify-e2e", min_model_calls=4, mcp_server=None))
    observed = [e for e in parse_events(export_raw) if e["data"].get("source") != "declared"]
    done = check_export(dump(observed), Expectations(agent="dify-e2e", mcp_server=None))
    assert done[-1] == "no declared event (traces not configured)"


def _mcp(kind: str, tool: str, status: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {"server": "notes", "tool": tool}
    if kind == "mcp.call":
        data["args_sha256"] = DIGEST
    else:
        data.update(result_sha256=DIGEST, status=status)
    return {"kind": kind, "agent": {"id": "dify-e2e"}, "data": data}


def test_observed_mcp_calls(export_raw: bytes) -> None:
    observed = [e for e in parse_events(export_raw) if e["data"].get("source") != "declared"]
    mcp = [
        _mcp("mcp.call", "echo"),
        _mcp("mcp.result", "echo", "ok"),
        _mcp("mcp.call", "explode"),
        _mcp("mcp.result", "explode", "tool_error"),
    ]
    expect = Expectations(agent="dify-e2e")
    done = check_export(dump(observed + mcp), expect)
    assert "failed MCP call explode recorded, status tool_error" in done
    with pytest.raises(ExportCheckError, match="echo recorded"):
        check_export(dump(observed + mcp[2:]), expect)
    bad = copy.deepcopy(mcp)
    bad[3]["data"]["status"] = "ok"
    with pytest.raises(ExportCheckError, match="tool_error"):
        check_export(dump(observed + bad), expect)
    bad = copy.deepcopy(mcp)
    bad[0]["data"]["args_sha256"] = "clear text"
    with pytest.raises(ExportCheckError, match="by hash"):
        check_export(dump(observed + bad), expect)
