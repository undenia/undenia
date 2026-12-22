# SPDX-License-Identifier: Apache-2.0
"""Assertions on a gateway export produced by Codex CLI sessions (#69).

Kept apart from ``run.py`` so that the unit tests can run them on a recorded
export (``tests/fixtures/export-codex-<version>.json``) without Codex or the
gateway.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any


class ExportCheckError(AssertionError):
    """An expectation on the export does not hold."""


@dataclass(frozen=True)
class Expectations:
    """What a Codex end-to-end run must have left in the chain."""

    agent: str
    requirements: bool = False
    failure_model: str = "always-fails"
    stdio_server: str = "records"
    http_server: str = "docs"


_B64URL = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


def is_digest(value: object) -> bool:
    """A SHA-256 digest as the gateway writes it: unpadded base64url, 43 characters."""
    return isinstance(value, str) and len(value) == 43 and set(value) <= _B64URL


def parse_events(raw: bytes) -> list[dict[str, Any]]:
    """Events of an export (checkpoints and headers left out)."""
    events = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        if isinstance(item, dict) and "kind" in item and "data" in item:
            events.append(item)
    return events


def count_leaks(raw: bytes, secrets: Iterable[str]) -> int:
    """How many of ``secrets`` appear in clear in ``raw``.

    Only a count is returned, so that no caller ends up printing a secret.
    """
    return sum(1 for value in secrets if value.encode() in raw)


def _value(v: dict[str, Any] | None) -> Any:
    if not v:
        return None
    return next(iter(v.values()))


# Span attributes every Codex span carries (tracing-opentelemetry): not interesting.
_SPAN_NOISE = frozenset(
    {"busy_ns", "idle_ns", "code.file.path", "code.line.number", "code.module.name", "target"}
    | {"thread.id", "thread.name", "level"}
)


def summarize_otlp_json(bodies: Iterable[bytes]) -> dict[str, dict[str, list[str]]]:
    """Attribute keys (never values) of Codex's OTLP/JSON exports.

    ``logs``: log event name -> keys; ``spans``: span name -> keys;
    ``span_events``: span event name -> keys. Only ``codex.*`` events and the
    spans of a turn (model call, tool dispatch) are kept.
    """
    logs: dict[str, set[str]] = {}
    spans: dict[str, set[str]] = {}
    events: dict[str, set[str]] = {}
    for body in bodies:
        doc = json.loads(body)
        for rl in doc.get("resourceLogs") or []:
            for sl in rl.get("scopeLogs") or []:
                for rec in sl.get("logRecords") or []:
                    attrs = {a["key"]: _value(a.get("value")) for a in rec.get("attributes") or []}
                    name = str(attrs.get("event.name") or rec.get("eventName") or "")
                    if name.startswith("codex."):
                        logs.setdefault(name, set()).update(attrs)
        for rs in doc.get("resourceSpans") or []:
            for ss in rs.get("scopeSpans") or []:
                for span in ss.get("spans") or []:
                    keys = {a["key"] for a in span.get("attributes") or []} - _SPAN_NOISE
                    if keys & {"tool_name", "call_id"} or span.get("name") in _TURN_SPANS:
                        spans.setdefault(str(span.get("name")), set()).update(keys)
                    for ev in span.get("events") or []:
                        attrs = {
                            a["key"]: _value(a.get("value")) for a in ev.get("attributes") or []
                        }
                        name = str(attrs.get("event.name") or "")
                        if name.startswith("codex."):
                            events.setdefault(name, set()).update(set(attrs) - _SPAN_NOISE)
    return {
        part: {name: sorted(keys) for name, keys in sorted(table.items())}
        for part, table in (("logs", logs), ("spans", spans), ("span_events", events))
    }


_TURN_SPANS = frozenset(
    {"session_task.turn", "run_turn", "handle_responses", "model_client.stream_responses_api"}
)


def _require(condition: bool, message: str, done: list[str]) -> None:
    if not condition:
        raise ExportCheckError(message)
    done.append(message)


def _pair(
    events: list[dict[str, Any]], server: str, tool: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    found = [
        e
        for e in events
        if e["kind"] in {"mcp.call", "mcp.result"}
        and e["data"].get("server") == server
        and e["data"].get("tool") == tool
    ]
    return (
        [e for e in found if e["kind"] == "mcp.call"],
        [e for e in found if e["kind"] == "mcp.result"],
    )


def model_calls(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``llm.*`` events of Responses API calls (Codex also posts analytics to the provider)."""
    return [
        e
        for e in events
        if e["kind"] in {"llm.request", "llm.response"}
        and str(e["data"].get("endpoint", "/responses")).split("?")[0].endswith("/responses")
    ]


def check_export(raw: bytes, expect: Expectations) -> list[str]:
    """Check the events; return the checks passed, raise :class:`ExportCheckError` otherwise."""
    done: list[str] = []
    events = parse_events(raw)
    observed = [e for e in events if e["data"].get("source") != "declared"]
    agent_events = [e for e in observed if e["kind"].startswith(("llm.", "mcp."))]
    _require(
        bool(agent_events) and all(e["agent"]["id"] == expect.agent for e in agent_events),
        f"llm.* and mcp.* events attributed to the gateway token ({expect.agent})",
        done,
    )
    calls = model_calls(observed)
    requests = [e for e in calls if e["kind"] == "llm.request"]
    responses = [e for e in calls if e["kind"] == "llm.response"]
    _require(
        len(requests) >= 7 and len(requests) == len(responses),
        f"model calls recorded as llm.request/llm.response pairs ({len(requests)})",
        done,
    )
    _require(
        {e["data"]["request_id"] for e in requests} == {e["data"]["request_id"] for e in responses},
        "each llm.request has its llm.response",
        done,
    )
    _require(
        all(is_digest(e["data"].get("body_sha256")) for e in requests + responses),
        "model bodies recorded by hash only (body_sha256)",
        done,
    )
    _require(
        all(e["data"].get("stream") is True for e in requests),
        "streamed model calls (Responses API, SSE) recorded",
        done,
    )
    failed = [e for e in responses if e["data"].get("model") == expect.failure_model]
    _require(
        bool(failed) and all(int(e["data"].get("status", 0)) >= 400 for e in failed),
        "rejected model call recorded with its HTTP status",
        done,
    )
    ok = [e for e in responses if e["data"].get("model") != expect.failure_model]
    _require(
        bool(ok) and all(e["data"].get("status") == 200 for e in ok),
        "successful model calls recorded with status 200",
        done,
    )
    _require(
        any(isinstance(e["data"].get("tokens_out"), int) for e in ok),
        "token usage recorded from the Responses stream",
        done,
    )

    calls_, results = _pair(observed, expect.stdio_server, "lookup")
    _require(
        len(calls_) >= 1 and len(results) >= 1,
        f"stdio MCP call recorded (mcp.call/mcp.result, server {expect.stdio_server})",
        done,
    )
    _require(
        all(e["data"].get("status") == "ok" for e in results)
        and all(is_digest(e["data"].get("args_sha256")) for e in calls_)
        and all(is_digest(e["data"].get("result_sha256")) for e in results),
        "stdio tool arguments and result recorded by hash, status ok",
        done,
    )
    calls_, results = _pair(observed, expect.http_server, "search")
    _require(
        len(calls_) >= 1 and len(results) >= 1,
        f"Streamable HTTP MCP call recorded (server {expect.http_server})",
        done,
    )
    _require(
        all(e["data"].get("status") == "ok" for e in results),
        "Streamable HTTP tool result status ok",
        done,
    )
    calls_, results = _pair(observed, expect.stdio_server, "drop_table")
    _require(
        len(calls_) >= 1
        and all(e["data"].get("policy") == "deny" for e in calls_)
        and len(results) >= 1
        and all(e["data"].get("status") == "blocked" for e in results),
        "tool denied by the gateway policy recorded as blocked",
        done,
    )
    if expect.requirements:
        models = Counter(str(e["data"].get("model")) for e in requests)
        _require(
            models["gpt-managed"] >= 2,
            "requirements.toml: model calls of the managed provider recorded",
            done,
        )
    return done
