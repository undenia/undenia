# SPDX-License-Identifier: Apache-2.0
"""Assertions on a gateway export holding Dify's model calls, MCP calls and traces (#72).

Shared by the local end-to-end check (``e2e/run.py``) and the Docker Compose
run against a real Dify (``examples/compose/ci/check.py``); the unit tests run
them on recorded exports.

Two kinds of evidence are checked:

- **observed** by the gateway (attributed to the Dify workspace's token): model
  calls of Dify's OpenAI-API-compatible provider (``llm.request`` /
  ``llm.response``) and MCP tool calls (``mcp.call`` / ``mcp.result``);
- **declared** by Dify's OpenTelemetry trace provider (attributed to the app's
  token, ``data.source = "declared"``): the same model and tool calls as Dify
  saw them, with the app named by ``declared_agent_id`` (the ``service.name``).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any


class ExportCheckError(AssertionError):
    """An expectation on the export does not hold."""


@dataclass(frozen=True)
class Expectations:
    """What a run must have left in the chain."""

    agent: str
    """Agent of the workspace's gateway token (observed events)."""
    min_model_calls: int = 3
    failed_model_call: bool = True
    streamed_model_call: bool = True
    mcp_server: str | None = "notes"
    mcp_ok_tool: str = "echo"
    mcp_failed_tool: str | None = "explode"
    declared_agent: str | None = None
    """Agent of the traces' gateway token; ``None``: no declared events expected."""
    declared_services: tuple[str, ...] = ()
    """``service.name`` of each app whose traces must be there."""
    declared_tools: tuple[str, ...] = ()
    """Tool names (Dify span names) that must appear in declared ``mcp.*`` events."""
    declared_failed_tool: str | None = None
    declared_content: bool = True
    """Traces sent with content (``capture_content``): every hash covers some content."""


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
    """How many of ``secrets`` appear in clear in the export (a count, never the values)."""
    return sum(1 for value in secrets if value and value.encode() in raw)


def _require(condition: bool, message: str, done: list[str]) -> None:
    if not condition:
        raise ExportCheckError(message)
    done.append(message)


def _kind(events: Iterable[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [e for e in events if e["kind"] == kind]


def _observed(events: list[dict[str, Any]], expect: Expectations, done: list[str]) -> None:
    observed = [
        e
        for e in events
        if e["kind"].startswith(("llm.", "mcp.")) and e["data"].get("source") != "declared"
    ]
    _require(
        bool(observed) and all(e["agent"]["id"] == expect.agent for e in observed),
        f"observed llm.* and mcp.* events attributed to the workspace token ({expect.agent})",
        done,
    )
    requests, responses = _kind(observed, "llm.request"), _kind(observed, "llm.response")
    _require(
        len(requests) >= expect.min_model_calls and len(requests) == len(responses),
        f"model calls recorded as llm.request/llm.response pairs ({len(requests)})",
        done,
    )
    _require(
        {e["data"]["request_id"] for e in requests} == {e["data"]["request_id"] for e in responses},
        "each llm.request has its llm.response",
        done,
    )
    _require(
        all(is_digest(e["data"].get("body_sha256")) for e in requests + responses)
        and not any(e["data"].get("body_stored") for e in requests + responses),
        "model bodies recorded by hash only (body_sha256, nothing stored)",
        done,
    )
    _require(
        all(e["data"].get("endpoint") == "/v1/chat/completions" for e in requests),
        "Dify's provider calls the gateway's Chat Completions route",
        done,
    )
    if expect.streamed_model_call:
        _require(
            any(e["data"].get("stream") is True for e in requests),
            "streamed model calls recorded",
            done,
        )
    failed = [e for e in responses if int(e["data"].get("status", 0)) >= 400]
    if expect.failed_model_call:
        _require(bool(failed), "failed model call recorded with its HTTP status", done)
    _require(
        any(e["data"].get("status") == 200 for e in responses),
        "successful model calls recorded with status 200",
        done,
    )
    if expect.mcp_server is None:
        return
    calls = [e for e in _kind(observed, "mcp.call") if e["data"].get("server") == expect.mcp_server]
    results = [
        e for e in _kind(observed, "mcp.result") if e["data"].get("server") == expect.mcp_server
    ]
    ok = [r for r in results if r["data"].get("tool") == expect.mcp_ok_tool]
    _require(
        any(c["data"].get("tool") == expect.mcp_ok_tool for c in calls)
        and bool(ok)
        and all(r["data"].get("status") == "ok" for r in ok),
        f"MCP call {expect.mcp_server}/{expect.mcp_ok_tool} recorded, status ok",
        done,
    )
    _require(
        all(is_digest(c["data"].get("args_sha256")) for c in calls)
        and all(is_digest(r["data"].get("result_sha256")) for r in results),
        "MCP arguments and results recorded by hash",
        done,
    )
    if expect.mcp_failed_tool:
        bad = [r for r in results if r["data"].get("tool") == expect.mcp_failed_tool]
        _require(
            bool(bad) and all(r["data"].get("status") == "tool_error" for r in bad),
            f"failed MCP call {expect.mcp_failed_tool} recorded, status tool_error",
            done,
        )


def _declared(events: list[dict[str, Any]], expect: Expectations, done: list[str]) -> None:
    declared = [e for e in events if e["data"].get("source") == "declared"]
    if expect.declared_agent is None:
        _require(not declared, "no declared event (traces not configured)", done)
        return
    _require(
        bool(declared) and all(e["agent"]["id"] == expect.declared_agent for e in declared),
        f"declared events attributed to the traces' token ({expect.declared_agent})",
        done,
    )
    services = {e["data"].get("declared_agent_id") for e in declared}
    _require(
        set(expect.declared_services) <= services,
        f"each app named by declared_agent_id ({', '.join(expect.declared_services)})",
        done,
    )
    _require(
        all(e["data"].get("via", {}).get("name") in services for e in declared)
        and all(e["data"].get("convention") == "gen_ai" for e in declared),
        "declared events carry via = the app's service.name, GenAI convention",
        done,
    )
    requests, responses = _kind(declared, "llm.request"), _kind(declared, "llm.response")
    _require(
        bool(requests) and len(requests) == len(responses),
        f"Dify's LLM spans declared as llm.request/llm.response pairs ({len(requests)})",
        done,
    )
    _require(
        all(is_digest(e["data"].get("body_sha256")) for e in requests + responses)
        and all(isinstance(e["data"].get("tokens_out"), int) for e in responses),
        "declared model calls carry content hashes and token counts",
        done,
    )
    calls, results = _kind(declared, "mcp.call"), _kind(declared, "mcp.result")
    tools = {e["data"].get("tool") for e in calls}
    _require(
        set(expect.declared_tools) <= tools,
        f"Dify's tool spans declared as mcp.call/mcp.result ({', '.join(sorted(map(str, tools)))})",
        done,
    )
    _require(
        all(str(e["data"].get("server", "")).endswith(":local") for e in calls + results)
        and len(calls) == len(results),
        "declared tool calls use server <service.name>:local, one result per call",
        done,
    )
    if expect.declared_failed_tool:
        bad = [r for r in results if r["data"].get("tool") == expect.declared_failed_tool]
        _require(
            bool(bad) and all(r["data"].get("error") for r in bad),
            f"failed tool span declared with an error ({expect.declared_failed_tool})",
            done,
        )
    if expect.declared_content:
        _require(
            any(not e["data"].get("body_missing") for e in requests)
            and any(not e["data"].get("body_missing") for e in responses)
            and any(not e["data"].get("args_missing") for e in calls)
            and any(not e["data"].get("result_missing") for e in results),
            "declared events hash Dify's content (prompts, outputs, tool inputs and outputs)",
            done,
        )


def check_export(raw: bytes, expect: Expectations) -> list[str]:
    """Check the events; return the checks passed, raise :class:`ExportCheckError` otherwise."""
    done: list[str] = []
    events = parse_events(raw)
    _require(bool(events), "the export holds events", done)
    _observed(events, expect, done)
    _declared(events, expect, done)
    return done
