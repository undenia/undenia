# SPDX-License-Identifier: Apache-2.0
"""e2e/checks.py on the export recorded from a real Codex session."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from checks import (
    CodexTool,
    Expectations,
    ExportCheckError,
    check_codex_tools,
    check_export,
    codex_tool_digests,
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


def codex_logs(*records: tuple[str, str, str]) -> bytes:
    """An OTLP/JSON log export with one ``codex.tool_result`` per (call id, arguments, output)."""
    recs = [
        {
            "eventName": "event otel/src/tool_result.rs:54",
            "attributes": [
                kv("event.name", "codex.tool_result"),
                kv("call_id", call_id),
                kv("arguments", args),
                kv("output", output),
            ],
        }
        for call_id, args, output in records
    ]
    recs.append({"attributes": [kv("event.name", "codex.user_prompt")]})
    return json.dumps({"resourceLogs": [{"scopeLogs": [{"logRecords": recs}]}]}).encode()


TOOLS = (
    CodexTool("call_a", "codex:local", "exec_command", True),
    CodexTool("call_b", "records", "drop_table", False),
)


def codex_events(logs: bytes) -> Events:
    digests = codex_tool_digests([logs])
    out: Events = []
    for t in TOOLS:
        args, result = digests[t.call_id]
        base = {
            "source": "declared",
            "convention": "codex",
            "server": t.server,
            "tool": t.tool,
            "call_id": t.call_id,
            "via": {"name": "codex_exec", "version": "0.179.0"},
            "args_sha256": args,
            "args_log_records": 1,
        }
        out.append({"kind": "mcp.call", "agent": {"id": "codex-e2e"}, "data": dict(base)})
        res = {**base, "result_sha256": result, "result_log_records": 1}
        res["status"] = "ok" if t.success else "error"
        if not t.success:
            res["error"] = "tool_failed"
        out.append({"kind": "mcp.result", "agent": {"id": "codex-e2e"}, "data": res})
    return out


def test_codex_tool_digests_follow_the_documented_form() -> None:
    from undenia.client import content_sha256

    logs = codex_logs(("call_a", '{"cmd": "ls"}', "out"))
    args, result = codex_tool_digests([logs])["call_a"]
    record = content_sha256(
        {"name": "codex.tool_result", "attributes": {"output": "out"}, "body": None}
    )
    assert result == content_sha256({"span": None, "logs": [record]})
    assert args != result
    assert set(codex_tool_digests([logs])) == {"call_a"}


def test_codex_tool_calls_pass(export_of: Export) -> None:
    logs = codex_logs(("call_a", "A", "B"), ("call_b", "C", "D"))
    done = check_codex_tools(export_of(codex_events(logs)), [logs], TOOLS, agent="codex-e2e")
    assert "call_b: status error" in done
    assert done[0].startswith("each of the 2 Codex tool calls")


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda ev: ev[:-1], "each of the 2"),
        (lambda ev: [*ev[:2], *ev[:2]], "one mcp.call / mcp.result pair"),
        (lambda ev: edit(ev, is_kind("mcp.call", call_id="call_a"), server="x"), "exec_command"),
        (lambda ev: edit(ev, is_kind("mcp.result", call_id="call_a"), via={}), "via codex_exec"),
        (lambda ev: edit(ev, is_kind("mcp.call"), args_sha256="x"), "hash of Codex's log"),
        (lambda ev: edit(ev, is_kind("mcp.result"), result_missing=True), "hash of Codex's log"),
        (lambda ev: edit(ev, is_kind("mcp.result", call_id="call_b"), status="ok"), "status"),
        (lambda ev: edit(ev, is_kind("mcp.result", call_id="call_b"), error=None), "status"),
    ],
)
def test_broken_codex_tool_calls_fail(
    export_of: Export, mutate: Callable[[Events], Events], message: str
) -> None:
    logs = codex_logs(("call_a", "A", "B"), ("call_b", "C", "D"))
    with pytest.raises(ExportCheckError, match=message):
        check_codex_tools(export_of(mutate(codex_events(logs))), [logs], TOOLS, "codex-e2e")


def test_codex_tool_calls_wrong_agent_or_missing_log(export_of: Export) -> None:
    logs = codex_logs(("call_a", "A", "B"), ("call_b", "C", "D"))
    with pytest.raises(ExportCheckError, match="attributed"):
        check_codex_tools(export_of(codex_events(logs)), [logs], TOOLS, "someone-else")
    partial = codex_logs(("call_a", "A", "B"))
    with pytest.raises(ExportCheckError, match="call_b: arguments"):
        check_codex_tools(export_of(codex_events(logs)), [partial], TOOLS, "codex-e2e")


@pytest.mark.parametrize("version", ["0.170.0", "0.179.0"])
def test_recorded_exports_of_each_version_pass(version: str, export_of: Export) -> None:
    from tests.conftest import FIXTURES, digest

    events: Events = json.loads((FIXTURES / f"export-codex-{version}.json").read_text())
    for i, e in enumerate(events):
        e["prev"] = digest(f"prev-{i}")
        for k, v in list(e["data"].items()):
            if v == "<digest>":
                e["data"][k] = digest(f"{i}-{k}")
    assert check_export(export_of(events), EXPECT)
    codex = [e for e in events if e["data"].get("convention") == "codex"]
    assert sorted(e["data"]["call_id"] for e in codex if e["kind"] == "mcp.call") == [
        f"call_e2e_{i}" for i in range(5)
    ]
