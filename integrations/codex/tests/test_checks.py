# SPDX-License-Identifier: Apache-2.0
"""e2e/checks.py on the export recorded from a real Codex session."""

from __future__ import annotations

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
    model_calls,
    parse_events,
    summarize_otlp_json,
)

Events = list[dict[str, Any]]
Export = Callable[[Events], bytes]
EXPECT = Expectations(agent="codex-e2e", requirements=True)


def test_recorded_export_passes(events: Events, export_of: Export) -> None:
    done = check_export(export_of(events), EXPECT)
    assert "tool denied by the gateway policy recorded as blocked" in done
    assert "requirements.toml: model calls of the managed provider recorded" in done


def test_analytics_calls_are_not_model_calls(events: Events) -> None:
    calls = model_calls(events)
    assert calls
    assert all(e["data"]["endpoint"] == "/v1/responses" for e in calls)
    assert any(e["data"].get("endpoint") == "/v1/analytics/codex/turn-costs" for e in events)


def drop(events: Events, pred: Callable[[dict[str, Any]], bool]) -> Events:
    return [e for e in events if not pred(e)]


def edit(events: Events, pred: Callable[[dict[str, Any]], bool], **data: Any) -> Events:
    out: Events = json.loads(json.dumps(events))
    for e in out:
        if pred(e):
            e["data"].update(data)
    return out


def is_kind(kind: str, **match: Any) -> Callable[[dict[str, Any]], bool]:
    return lambda e: e["kind"] == kind and all(e["data"].get(k) == v for k, v in match.items())


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda ev: edit(ev, is_kind("llm.request"), body_sha256="clear"), "by hash only"),
        (lambda ev: drop(ev, is_kind("llm.response", model="gpt-test")), "pairs"),
        (lambda ev: edit(ev, is_kind("llm.request"), stream=False), "streamed"),
        (
            lambda ev: edit(ev, is_kind("llm.response", model="always-fails"), status=200),
            "rejected",
        ),
        (lambda ev: edit(ev, is_kind("llm.response", model="gpt-test"), status=500), "status 200"),
        (lambda ev: edit(ev, is_kind("llm.response"), tokens_out=None), "token usage"),
        (lambda ev: drop(ev, is_kind("mcp.result", tool="lookup")), "stdio MCP call"),
        (lambda ev: edit(ev, is_kind("mcp.result", tool="lookup"), status="error"), "status ok"),
        (lambda ev: drop(ev, is_kind("mcp.call", server="docs")), "Streamable HTTP MCP call"),
        (lambda ev: edit(ev, is_kind("mcp.result", server="docs"), status="error"), "HTTP tool"),
        (lambda ev: edit(ev, is_kind("mcp.call", tool="drop_table"), policy="allow"), "denied"),
        (lambda ev: edit(ev, is_kind("llm.request", model="gpt-managed"), model="x"), "managed"),
    ],
)
def test_broken_exports_fail(
    events: Events, export_of: Export, mutate: Callable[[Events], Events], message: str
) -> None:
    with pytest.raises(ExportCheckError, match=message):
        check_export(export_of(mutate(events)), EXPECT)


def test_mismatched_request_ids_fail(events: Events, export_of: Export) -> None:
    out = json.loads(json.dumps(events))
    next(e for e in model_calls(out) if e["kind"] == "llm.request")["data"]["request_id"] = "other"
    with pytest.raises(ExportCheckError, match=r"has its llm\.response"):
        check_export(export_of(out), EXPECT)


def test_wrong_agent_fails(events: Events, export_of: Export) -> None:
    with pytest.raises(ExportCheckError, match="attributed"):
        check_export(export_of(events), Expectations(agent="someone-else"))


def test_parse_and_helpers(events: Events, export_of: Export) -> None:
    raw = export_of(events)
    assert len(parse_events(raw + b"\n\n")) == len(events)
    assert count_leaks(raw, ["codex-e2e", "never-there"]) == 1
    assert is_digest("A" * 43)
    assert not is_digest("A" * 42)
    assert not is_digest(None)


def kv(key: str, value: str) -> dict[str, Any]:
    return {"key": key, "value": {"stringValue": value}}


def test_summarize_otlp_json_keeps_keys_only() -> None:
    logs = {
        "resourceLogs": [
            {
                "scopeLogs": [
                    {
                        "logRecords": [
                            {
                                "attributes": [
                                    kv("event.name", "codex.tool_result"),
                                    kv("arguments", "SECRET"),
                                ]
                            },
                            {"attributes": [kv("event.name", "other")]},
                            {"eventName": "codex.x", "attributes": [{"key": "empty", "value": {}}]},
                        ]
                    }
                ]
            }
        ]
    }
    spans = {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "name": "exec_command",
                                "attributes": [kv("tool_name", "x"), kv("busy_ns", "1")],
                                "events": [
                                    {
                                        "attributes": [
                                            kv("event.name", "codex.tool_result"),
                                            kv("output_length", "3"),
                                        ]
                                    },
                                    {"attributes": [kv("event.name", "noise")]},
                                ],
                            },
                            {"name": "fs.read_file", "attributes": [kv("sandboxed", "true")]},
                            {"name": "run_turn", "attributes": [kv("turn.id", "t")]},
                        ]
                    }
                ]
            }
        ]
    }
    out = summarize_otlp_json([json.dumps(logs).encode(), json.dumps(spans).encode()])
    assert out == {
        "logs": {"codex.tool_result": ["arguments", "event.name"], "codex.x": ["empty"]},
        "spans": {"exec_command": ["tool_name"], "run_turn": ["turn.id"]},
        "span_events": {"codex.tool_result": ["event.name", "output_length"]},
    }
    assert "SECRET" not in json.dumps(out)
