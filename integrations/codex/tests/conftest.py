# SPDX-License-Identifier: Apache-2.0
"""Fixtures recorded from a real Codex CLI 0.179.0 session through undenia-gateway.

``fixtures/*-codex-0.179.0.json`` were written by ``e2e/run.py --capture`` and
``e2e/fixtures.py``: what Codex sent to the provider (content replaced by
``<content>``), the gateway's events (digests replaced by ``<digest>``) and
the attribute keys of Codex's OpenTelemetry logs, spans and span events.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shlex
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).parent.parent
VERSION = "0.179.0"


def digest(seed: str) -> str:
    raw = hashlib.sha256(seed.encode()).digest()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def load_events() -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = json.loads(
        (FIXTURES / f"export-codex-{VERSION}.json").read_text()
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


def toml_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def fake_mcp_config(calls: list[list[str]] | None = None) -> Callable[[list[str]], str]:
    """Prints what ``undenia-gateway mcp-config --client codex`` prints (same format)."""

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
        out = ["# toml: ~/.codex/config.toml", f"[mcp_servers.{server}]"]
        if rest:
            wrapper = ["mcp-stdio", "--server", server, "--gateway", gateway]
            if token_file:
                wrapper += ["--token-file", token_file]
            wrapper += ["--", *rest]
            out.append(f"command = {toml_str(bin_)}")
            out.append("args = [" + ", ".join(toml_str(a) for a in wrapper) + "]")
            if not token_file:
                out.append('env_vars = ["UNDENIA_GATEWAY_TOKEN"]')
        else:
            out.append(f"url = {toml_str(f'{gateway}/mcp/{server}')}")
            if token_file:
                helper = shlex.join([bin_, "mcp-headers", "--token-file", token_file])
                out.append(f"http_headers_helper = {toml_str(helper)}")
            else:
                out.append('bearer_token_env_var = "UNDENIA_GATEWAY_TOKEN"')
        return "\n".join(out) + "\n"

    return call


@pytest.fixture
def events() -> list[dict[str, Any]]:
    return load_events()


@pytest.fixture
def export_of() -> Callable[[list[dict[str, Any]]], bytes]:
    return to_export


@pytest.fixture
def codex_requests() -> list[dict[str, Any]]:
    data: list[dict[str, Any]] = json.loads(
        (FIXTURES / f"requests-codex-{VERSION}.json").read_text()
    )
    return data


@pytest.fixture
def otel() -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / f"otel-codex-{VERSION}.json").read_text())
    return data
