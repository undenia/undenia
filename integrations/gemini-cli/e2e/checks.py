# SPDX-License-Identifier: Apache-2.0
"""Assertions on a gateway export produced by Gemini CLI sessions (#70).

Kept apart from ``run.py`` so that the unit tests can run them on a recorded
export (``tests/fixtures/export-gemini-cli-<version>.json``) without Gemini
CLI or the gateway.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any


class ExportCheckError(AssertionError):
    """An expectation on the export does not hold."""


@dataclass(frozen=True)
class Expectations:
    """What a Gemini CLI end-to-end run must have left in the chain."""

    agent: str
    system_settings: bool = False
    model: str = "gemini-test"
    failure_model: str = "always-fails"
    managed_model: str = "gemini-managed"
    stdio_server: str = "records"
    http_server: str = "docs"


_B64URL = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
# Gemini API paths: /v1beta/models/<model>:<method>
_GEMINI_PATH = re.compile(r"/v1(?:beta|alpha)?/models/([^/:]+):([A-Za-z]+)$")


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


def gemini_call(event: dict[str, Any]) -> tuple[str, str] | None:
    """(model, method) of an ``llm.*`` event on a Gemini API path, else ``None``.

    The Gemini API names the model in the path, not in the body: the gateway's
    ``endpoint`` (``/v1beta/models/<model>:streamGenerateContent``) carries it.
    """
    m = _GEMINI_PATH.search(str(event["data"].get("endpoint", "")).split("?")[0])
    return (m.group(1), m.group(2)) if m else None


def model_calls(events: list[dict[str, Any]], model: str | None = None) -> list[dict[str, Any]]:
    """``llm.*`` events of Gemini API calls, of one model when given."""
    out = []
    for e in events:
        if e["kind"] not in {"llm.request", "llm.response"}:
            continue
        call = gemini_call(e)
        if call and (model is None or call[0] == model):
            out.append(e)
    return out


def _value(v: dict[str, Any] | None) -> Any:
    if not v:
        return None
    return next(iter(v.values()))


def summarize_otlp_json(bodies: Iterable[bytes]) -> dict[str, Any]:
    """Attribute keys (never values) of Gemini CLI's OTLP/JSON exports.

    ``resource``: resource attribute keys; ``logs``: log event name -> keys;
    ``spans``: span name -> keys. Only Gemini CLI's own spans and events
    (``gemini_cli.*``, ``gen_ai.*``) are kept, not HTTP client spans.
    """
    resource: set[str] = set()
    logs: dict[str, set[str]] = {}
    spans: dict[str, set[str]] = {}
    for body in bodies:
        try:
            doc = json.loads(body)
        except ValueError:
            continue
        for part in ("resourceLogs", "resourceSpans", "resourceMetrics"):
            for r in doc.get(part) or []:
                resource.update(a["key"] for a in (r.get("resource") or {}).get("attributes") or [])
        for rl in doc.get("resourceLogs") or []:
            for sl in rl.get("scopeLogs") or []:
                for rec in sl.get("logRecords") or []:
                    attrs = {a["key"]: _value(a.get("value")) for a in rec.get("attributes") or []}
                    name = str(attrs.get("event.name") or rec.get("eventName") or "")
                    if name.startswith(("gemini_cli.", "gen_ai.")):
                        logs.setdefault(name, set()).update(attrs)
        for rs in doc.get("resourceSpans") or []:
            for ss in rs.get("scopeSpans") or []:
                for span in ss.get("spans") or []:
                    keys = {a["key"] for a in span.get("attributes") or []}
                    if any(k.startswith("gen_ai.") for k in keys):
                        spans.setdefault(str(span.get("name")), set()).update(keys)
    return {
        "resource": sorted(resource),
        "logs": {name: sorted(keys) for name, keys in sorted(logs.items())},
        "spans": {name: sorted(keys) for name, keys in sorted(spans.items())},
    }


def otlp_strings(bodies: Iterable[bytes], *, resource: bool) -> bytes:
    """The span, log and metric part of OTLP/JSON exports, or only their resources."""
    out: list[str] = []
    for body in bodies:
        try:
            doc = json.loads(body)
        except ValueError:
            continue
        for part in ("resourceLogs", "resourceSpans", "resourceMetrics"):
            for r in doc.get(part) or []:
                if resource:
                    out.append(json.dumps(r.get("resource") or {}))
                else:
                    out.append(json.dumps({k: v for k, v in r.items() if k != "resource"}))
    return "\n".join(out).encode()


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
    session = model_calls(observed, expect.model)
    _require(
        any(gemini_call(e) == (expect.model, "streamGenerateContent") for e in session),
        "streamed model calls (streamGenerateContent, SSE) recorded, model in the endpoint",
        done,
    )
    failed = model_calls(responses, expect.failure_model)
    _require(
        bool(failed) and all(int(e["data"].get("status", 0)) >= 400 for e in failed),
        "rejected model call recorded with its HTTP status",
        done,
    )
    ok = [e for e in responses if (gemini_call(e) or ("", ""))[0] != expect.failure_model]
    _require(
        bool(ok) and all(e["data"].get("status") == 200 for e in ok),
        "successful model calls recorded with status 200",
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
    if expect.system_settings:
        managed = model_calls(requests, expect.managed_model)
        _require(
            len(managed) >= 2,
            "system settings: model calls of the managed session recorded",
            done,
        )
    return done
