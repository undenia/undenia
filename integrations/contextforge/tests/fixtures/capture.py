# SPDX-License-Identifier: Apache-2.0
"""Capture the hook payloads of the installed ContextForge release.

    uv run python -m tests.fixtures.capture tests/fixtures/contextforge-<version>.json

Runs a real ContextForge in front of ``tests/mcp_server.py`` with a plugin that
writes what its hooks receive. Content and identifiers are test values.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from cpex.framework import (
    Plugin,
    PluginContext,
    ToolPostInvokePayload,
    ToolPostInvokeResult,
    ToolPreInvokePayload,
    ToolPreInvokeResult,
)

from tests.gateway import contextforge

CONFIG = """
plugins:
  - name: Capture
    kind: tests.fixtures.capture.CapturePlugin
    hooks: [tool_pre_invoke, tool_post_invoke]
    mode: sequential
    priority: 1000
plugin_dirs: []
plugin_settings: {plugin_timeout: 30}
"""


def _plain(value: Any) -> Any:
    """Copy-on-write containers of the plugin framework, as plain JSON values."""
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


class CapturePlugin(Plugin):
    def _write(self, hook: str, payload: Any, context: PluginContext) -> None:
        record = {
            "hook": hook,
            "payload": {name: _plain(value) for name, value in payload if name != "headers"},
            "global_context": context.global_context.model_dump(mode="json"),
        }
        with Path(os.environ["CAPTURE_FILE"]).open("a", encoding="utf-8") as out:
            out.write(json.dumps(record) + "\n")

    async def tool_pre_invoke(
        self, payload: ToolPreInvokePayload, context: PluginContext
    ) -> ToolPreInvokeResult:
        self._write("tool_pre_invoke", payload, context)
        return ToolPreInvokeResult()

    async def tool_post_invoke(
        self, payload: ToolPostInvokePayload, context: PluginContext
    ) -> ToolPostInvokeResult:
        self._write("tool_post_invoke", payload, context)
        return ToolPostInvokeResult()


def _scrub(text: str) -> str:
    text = re.sub(r"eyJ[\w-]+\.[\w-]+\.[\w-]+", "JWT-REMOVED", text)
    return re.sub(r"(127\.0\.0\.1|localhost):\d+", r"\1:8000", text)


def main(out: Path) -> None:
    work = Path(tempfile.mkdtemp(prefix="cf-capture-"))
    config, lines = work / "plugins.yaml", work / "capture.jsonl"
    config.write_text(CONFIG)
    root = str(Path(__file__).resolve().parents[2])
    extra = {"CAPTURE_FILE": str(lines), "PYTHONPATH": root}
    with contextforge(work / "cf", config, extra) as cf:
        cf.call("payroll-payroll-lookup", {"query": "ARG-MARK-7781"})
        cf.call("payroll-broken-tool", {"query": "ARG-MARK-7781"})
    records = [json.loads(line) for line in _scrub(lines.read_text()).splitlines()]
    out.write_text(json.dumps(records, indent=1, sort_keys=True) + "\n")
    print(f"{len(records)} hook calls written to {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
