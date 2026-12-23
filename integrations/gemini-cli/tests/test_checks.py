# SPDX-License-Identifier: Apache-2.0
"""e2e/checks.py on the export recorded from a real Gemini CLI session."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from checks import (
    Expectations,
    ExportCheckError,
    check_export,
    count_leaks,
    gemini_call,
    is_digest,
    model_calls,
    otlp_strings,
    parse_events,
    summarize_otlp_json,
)

Events = list[dict[str, Any]]
Export = Callable[[Events], bytes]
EXPECT = Expectations(agent="gemini-cli-e2e", system_settings=True)


def test_recorded_export_passes(events: Events, export_of: Export) -> None:
    done = check_export(export_of(events), EXPECT)
    assert "tool denied by the gateway policy recorded as blocked" in done
    assert "system settings: model calls of the managed session recorded" in done


def test_model_is_named_in_the_endpoint(events: Events) -> None:
    calls = model_calls(events)
    assert calls
    assert {gemini_call(e) for e in calls} >= {
        ("gemini-test", "streamGenerateContent"),
        ("always-fails", "streamGenerateContent"),
    }
    assert model_calls(events, "gemini-managed")
    assert gemini_call({"data": {"endpoint": "/v1/chat/completions"}}) is None


def drop(events: Events, pred: Callable[[dict[str, Any]], bool]) -> Events:
    return [e for e in events if not pred(e)]


def edit(events: Events, pred: Callable[[dict[str, Any]], bool], **data: Any) -> Events:
    out: Events = json.loads(json.dumps(events))
    for e in out:
        if pred(e):
            e["data"].update(data)
    return out


def is_kind(kind: str, model: str | None = None, **match: Any) -> Callable[[dict[str, Any]], bool]:
    def pred(e: dict[str, Any]) -> bool:
        if e["kind"] != kind or not all(e["data"].get(k) == v for k, v in match.items()):
            return False
        return model is None or (gemini_call(e) or ("", ""))[0] == model

    return pred


def declared(kind: str | None = None, **match: Any) -> Callable[[dict[str, Any]], bool]:
    def pred(e: dict[str, Any]) -> bool:
        return (
            e["data"].get("source") == "declared"
            and (kind is None or e["kind"] == kind)
            and all(e["data"].get(k) == v for k, v in match.items())
        )

    return pred


def test_without_telemetry_the_declared_checks_are_skipped(
    events: Events, export_of: Export
) -> None:
    out = drop(events, declared())
    done = check_export(export_of(out), replace(EXPECT, telemetry=False))
    assert not any("declared" in line for line in done)


STREAM = "/v1beta/models/gemini-test:generateContent"


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda ev: edit(ev, is_kind("llm.request"), body_sha256="clear"), "by hash only"),
        (lambda ev: drop(ev, is_kind("llm.response", "gemini-test")), "pairs"),
        (
            lambda ev: edit(
                edit(ev, is_kind("llm.request", "gemini-test"), endpoint=STREAM),
                is_kind("llm.response", "gemini-test"),
                endpoint=STREAM,
            ),
            "streamed",
        ),
        (lambda ev: edit(ev, is_kind("llm.response", "always-fails"), status=200), "rejected"),
        (lambda ev: edit(ev, is_kind("llm.response", "gemini-test"), status=500), "status 200"),
        (lambda ev: drop(ev, is_kind("mcp.result", tool="lookup")), "stdio MCP call"),
        (lambda ev: edit(ev, is_kind("mcp.result", tool="lookup"), status="error"), "status ok"),
        (lambda ev: drop(ev, is_kind("mcp.call", server="docs")), "Streamable HTTP MCP call"),
        (lambda ev: edit(ev, is_kind("mcp.result", server="docs"), status="error"), "HTTP tool"),
        (lambda ev: edit(ev, is_kind("mcp.call", tool="drop_table"), policy="allow"), "denied"),
        (
            lambda ev: edit(
                ev,
                is_kind("llm.request", "gemini-managed"),
                endpoint="/v1beta/models/x:y",
                model="x",
            ),
            "managed",
        ),
        # Gemini dialect of the generic upstream.
        (lambda ev: edit(ev, is_kind("llm.request", "gemini-test"), model=""), "from the path"),
        (lambda ev: edit(ev, is_kind("llm.request", "gemini-test"), stream=False), "stream"),
        (lambda ev: edit(ev, is_kind("llm.response", status=200), tokens_out=0), "usageMetadata"),
        # Gemini CLI's telemetry, mapped by the receiver.
        (lambda ev: drop(ev, declared("mcp.call", tool="write_file")), "once"),
        (lambda ev: edit(ev, declared("mcp.call"), call_id="same"), "once"),
        (lambda ev: edit(ev, declared("mcp.call"), server="other:local"), "once"),
        (lambda ev: edit(ev, declared("mcp.call"), tool="mcp_records_lookup"), "MCP tools"),
        (lambda ev: edit(ev, declared("llm.request"), model="unknown"), "declared model"),
        (lambda ev: edit(ev, declared("llm.response"), tokens_in=0), "declared model"),
        (lambda ev: edit(ev, declared("mcp.call"), args_missing=True), "hashed"),
        (lambda ev: edit(ev, declared("mcp.result"), result_missing=None), "absent"),
        (lambda ev: edit(ev, declared("mcp.call"), convention="gen_ai"), "telemetry mapped"),
        (lambda ev: drop(ev, declared()), "telemetry mapped"),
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
    assert count_leaks(raw, ["gemini-cli-e2e", "never-there"]) == 1
    assert is_digest("A" * 43)
    assert not is_digest("A" * 42)
    assert not is_digest(None)


def kv(key: str, value: str) -> dict[str, Any]:
    return {"key": key, "value": {"stringValue": value}}


RESOURCE = {"attributes": [kv("service.name", "gemini-cli"), kv("process.command_args", "P")]}


def otlp_bodies() -> list[bytes]:
    logs = {
        "resourceLogs": [
            {
                "resource": RESOURCE,
                "scopeLogs": [
                    {
                        "logRecords": [
                            {
                                "attributes": [
                                    kv("event.name", "gemini_cli.tool_call"),
                                    kv("function_args", "SECRET"),
                                ]
                            },
                            {"attributes": [kv("event.name", "other")]},
                            {
                                "eventName": "gen_ai.x",
                                "attributes": [{"key": "empty", "value": {}}],
                            },
                        ]
                    }
                ],
            }
        ]
    }
    spans = {
        "resourceSpans": [
            {
                "resource": RESOURCE,
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "name": "tool_call",
                                "attributes": [
                                    kv("gen_ai.tool.name", "x"),
                                    kv("gen_ai.input.messages", "SECRET"),
                                ],
                            },
                            {"name": "GET", "attributes": [kv("http.url", "u")]},
                        ]
                    }
                ],
            }
        ]
    }
    metrics = {"resourceMetrics": [{"resource": RESOURCE, "scopeMetrics": []}]}
    return [json.dumps(d).encode() for d in (logs, spans, metrics)] + [b"not json"]


def test_summarize_otlp_json_keeps_keys_only() -> None:
    out = summarize_otlp_json(otlp_bodies())
    assert out == {
        "resource": ["process.command_args", "service.name"],
        "logs": {"gemini_cli.tool_call": ["event.name", "function_args"], "gen_ai.x": ["empty"]},
        "spans": {"tool_call": ["gen_ai.input.messages", "gen_ai.tool.name"]},
    }
    assert "SECRET" not in json.dumps(out)


def test_otlp_strings_splits_resources_from_records() -> None:
    bodies = otlp_bodies()
    records = otlp_strings(bodies, resource=False)
    resources = otlp_strings(bodies, resource=True)
    assert b"SECRET" in records
    assert b"process.command_args" not in records
    assert b"process.command_args" in resources
    assert b"SECRET" not in resources
