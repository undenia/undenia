# SPDX-License-Identifier: Apache-2.0
"""Assertions on a gateway export produced by a Goose session (#59).

Kept apart from ``run.py`` so that the unit tests can run them on a recorded
export (``tests/fixtures/export.jsonl``) without Goose or the gateway.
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
    """What a Goose end-to-end run must have left in the chain."""

    agent: str
    recipe: bool = True
    failure_model: str = "always-fails"
    stdio_server: str = "records"
    http_server: str = "docs"
    recipe_server: str = "filesystem"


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


def _require(condition: bool, message: str, done: list[str]) -> None:
    if not condition:
        raise ExportCheckError(message)
    done.append(message)


def _calls(events: Iterable[dict[str, Any]], server: str, tool: str) -> list[dict[str, Any]]:
    return [
        e
        for e in events
        if e["kind"] in {"mcp.call", "mcp.result"}
        and e["data"].get("server") == server
        and e["data"].get("tool") == tool
    ]


def _pair(
    events: list[dict[str, Any]], server: str, tool: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    found = _calls(events, server, tool)
    return (
        [e for e in found if e["kind"] == "mcp.call"],
        [e for e in found if e["kind"] == "mcp.result"],
    )


def count_leaks(raw: bytes, secrets: Iterable[str]) -> int:
    """How many of ``secrets`` appear in clear in the export.

    Only a count is returned, so that no caller ends up printing a secret.
    """
    return sum(1 for value in secrets if value.encode() in raw)


def check_export(raw: bytes, expect: Expectations) -> list[str]:
    """Check the events; return the checks passed, raise :class:`ExportCheckError` otherwise."""
    done: list[str] = []

    events = parse_events(raw)
    _require(
        all(e["data"].get("source") != "declared" for e in events),
        "every event was observed by the gateway (none declared)",
        done,
    )
    agent_events = [e for e in events if e["kind"].startswith(("llm.", "mcp."))]
    _require(
        bool(agent_events) and all(e["agent"]["id"] == expect.agent for e in agent_events),
        f"llm.* and mcp.* events attributed to the gateway token ({expect.agent})",
        done,
    )

    requests = [e for e in events if e["kind"] == "llm.request"]
    responses = [e for e in events if e["kind"] == "llm.response"]
    _require(
        len(requests) >= 4 and len(requests) == len(responses),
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
        any(e["data"].get("stream") is True for e in requests),
        "streamed model calls recorded",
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

    calls, results = _pair(events, expect.stdio_server, "lookup")
    _require(
        len(calls) >= 1 and len(results) >= 1,
        f"stdio extension call recorded (mcp.call/mcp.result, server {expect.stdio_server})",
        done,
    )
    _require(
        all(e["data"].get("status") == "ok" for e in results)
        and all(is_digest(e["data"].get("args_sha256")) for e in calls)
        and all(is_digest(e["data"].get("result_sha256")) for e in results),
        "stdio tool arguments and result recorded by hash, status ok",
        done,
    )
    calls, results = _pair(events, expect.http_server, "search")
    _require(
        len(calls) >= 1 and len(results) >= 1,
        f"Streamable HTTP extension call recorded (server {expect.http_server})",
        done,
    )
    _require(
        all(e["data"].get("status") == "ok" for e in results),
        "Streamable HTTP tool result status ok",
        done,
    )
    calls, results = _pair(events, expect.stdio_server, "drop_table")
    _require(
        len(calls) >= 1
        and all(e["data"].get("policy") == "deny" for e in calls)
        and len(results) >= 1
        and all(e["data"].get("status") == "blocked" for e in results),
        "tool denied by the gateway policy recorded as blocked",
        done,
    )
    if expect.recipe:
        calls, results = _pair(events, expect.recipe_server, "list_directory")
        _require(
            len(calls) >= 1
            and len(results) >= 1
            and all(e["data"].get("status") == "ok" for e in results),
            f"recipe extension call recorded (server {expect.recipe_server})",
            done,
        )
    return done
