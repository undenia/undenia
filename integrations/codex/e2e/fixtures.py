# SPDX-License-Identifier: Apache-2.0
"""Turn what ``run.py --capture DIR`` recorded into test fixtures, content replaced.

    uv run --no-sync python e2e/fixtures.py DIR tests/fixtures 0.179.0

- ``requests-codex-<v>.json``: what Codex sent to the provider (through the
  gateway). Every instruction, message, tool argument, tool output and tool
  description is replaced by ``<content>``; the structure (paths, models,
  ``stream``, tool names and namespaces, item types) is kept.
- ``export-codex-<v>.json``: the gateway's events, with digests and chain
  links replaced by ``<digest>`` (no high-entropy strings in the repository).
- ``otel-codex-<v>.json``: attribute *keys* of Codex's OTLP logs, spans and
  span events (``checks.summarize_otlp_json``); no value is kept.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from checks import is_digest, parse_events

CONTENT = "<content>"
# Keys whose value is text written by the user, the model or a tool.
TEXT_KEYS = frozenset(
    {"text", "content", "arguments", "output", "instructions", "description", "summary"}
)
# Keys kept as they are: structure, not content.
STRUCTURE_KEYS = frozenset(
    {"type", "role", "name", "namespace", "status", "call_id", "id", "model", "stream", "strict"}
)


def scrub(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        if key in {"parameters", "input_schema", "inputSchema", "schema"}:
            return {"type": value.get("type", "object"), "properties": CONTENT}
        return {k: scrub(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, key) for v in value]
    if isinstance(value, str):
        if key in STRUCTURE_KEYS:
            return value
        if key in TEXT_KEYS or len(value) > 40:
            return CONTENT
        return value
    return value


def scrub_requests(seen: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for item in seen:
        body = item["body"]
        out.append(
            {
                "path": item["path"],
                "body": {
                    "model": body.get("model"),
                    "stream": body.get("stream"),
                    "store": body.get("store"),
                    "tool_choice": body.get("tool_choice"),
                    "parallel_tool_calls": body.get("parallel_tool_calls"),
                    "instructions": CONTENT if body.get("instructions") else None,
                    "tools": scrub(body.get("tools") or []),
                    "input": scrub(body.get("input") or []),
                },
            }
        )
    return out


def scrub_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for event in events:
        e = dict(event)
        e["prev"] = "<digest>"
        e["sensor"] = "<sensor>"
        e.pop("sig", None)
        e["data"] = {k: "<digest>" if is_digest(v) else v for k, v in e["data"].items()}
        out.append(e)
    return out


def main(argv: list[str]) -> int:
    src, dst, version = Path(argv[1]), Path(argv[2]), argv[3]
    seen = json.loads((src / "requests.json").read_text())
    (dst / f"requests-codex-{version}.json").write_text(
        json.dumps(scrub_requests(seen), indent=1) + "\n"
    )
    events = parse_events((src / "export.jsonl").read_bytes())
    (dst / f"export-codex-{version}.json").write_text(
        json.dumps(scrub_events(events), indent=1, sort_keys=True) + "\n"
    )
    otel = json.loads((src / "otlp.json").read_text())
    (dst / f"otel-codex-{version}.json").write_text(json.dumps(otel, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
