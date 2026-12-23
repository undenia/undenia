# SPDX-License-Identifier: Apache-2.0
"""Fixtures recorded from a real Gemini CLI 0.74.1 session through undenia-gateway.

``fixtures/*-gemini-cli-0.74.1.json`` were written by ``e2e/run.py --capture``
and ``e2e/fixtures.py``: what Gemini CLI sent to the Gemini API (content
replaced by ``<content>``), the gateway's events (digests replaced by
``<digest>``) and the attribute keys of Gemini CLI's OpenTelemetry resources,
logs and spans.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).parent.parent
VERSION = "0.74.1"


def digest(seed: str) -> str:
    raw = hashlib.sha256(seed.encode()).digest()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def load_events() -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = json.loads(
        (FIXTURES / f"export-gemini-cli-{VERSION}.json").read_text()
    )
    for i, e in enumerate(events):
        e["sensor"] = "01a29e05-7be3-75cf-92d9-302118a29641"
        e["prev"] = digest(f"prev-{i}")
        for k, v in list(e["data"].items()):
            if v == "<digest>":
                e["data"][k] = digest(f"{i}-{k}")
    return events


def to_export(events: list[dict[str, Any]]) -> bytes:
    lines = [json.dumps(e, sort_keys=True) for e in events]
    # A checkpoint line, as in a real export: ignored by the checks.
    lines.insert(1, json.dumps({"type": "checkpoint", "seq": 0, "v": 1}))
    return ("\n".join(lines) + "\n").encode()


def fake_mcp_config(calls: list[list[str]] | None = None) -> Callable[[list[str]], str]:
    """Prints what ``undenia-gateway mcp-config --client gemini`` prints (same format)."""

    def call(args: list[str]) -> str:
        if calls is not None:
            calls.append(list(args))
        opts: dict[str, str] = {}
        rest: list[str] = []
        it = iter(args)
        for a in it:
            if a == "--":
                rest = list(it)
                break
            opts[a] = next(it)
        server, gateway, bin_ = opts["--server"], opts["--gateway"], opts["--bin"]
        token_file = opts.get("--token-file")
        entry: dict[str, Any]
        if rest:
            wrapper = ["mcp-stdio", "--server", server, "--gateway", gateway]
            if token_file:
                wrapper += ["--token-file", token_file]
            entry = {"command": bin_, "args": [*wrapper, "--", *rest]}
            if not token_file:
                entry["env"] = {"UNDENIA_GATEWAY_TOKEN": "$UNDENIA_GATEWAY_TOKEN"}
        else:
            if token_file:
                raise AssertionError("Gemini CLI has no headers helper: no --token-file for HTTP")
            entry = {
                "httpUrl": f"{gateway}/mcp/{server}",
                "headers": {"Authorization": "Bearer $UNDENIA_GATEWAY_TOKEN"},
            }
        doc: dict[str, Any] = {"mcpServers": {server: entry}}
        if not token_file or not rest:
            doc["security"] = {
                "environmentVariableRedaction": {"allowed": ["UNDENIA_GATEWAY_TOKEN"]}
            }
        header = [
            "# json: ~/.gemini/settings.json (user) or .gemini/settings.json (project)",
            "# Format reference: https://geminicli.com/docs/tools/mcp-server/",
        ]
        return "\n".join(header) + "\n" + json.dumps(doc, indent=2) + "\n"

    return call


@pytest.fixture
def events() -> list[dict[str, Any]]:
    return load_events()


@pytest.fixture
def export_of() -> Callable[[list[dict[str, Any]]], bytes]:
    return to_export


@pytest.fixture
def gemini_requests() -> list[dict[str, Any]]:
    data: list[dict[str, Any]] = json.loads(
        (FIXTURES / f"requests-gemini-cli-{VERSION}.json").read_text()
    )
    return data


@pytest.fixture
def otel() -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / f"otel-gemini-cli-{VERSION}.json").read_text())
    return data
