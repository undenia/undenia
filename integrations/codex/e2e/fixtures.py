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

With a fourth argument, also writes the OTLP/JSON requests Codex exported
(``traces-NN.json``, ``logs-NN.json``) to that directory, for the gateway's
receiver tests (``gateway/tests/fixtures/otlp/codex/<v>``)::

    uv run --no-sync python e2e/fixtures.py DIR tests/fixtures 0.179.0 \
        ../../gateway/tests/fixtures/otlp/codex/0.179.0

The ``arguments`` and ``output`` of each ``codex.tool_result`` log record
become ``<content: arguments of CALL_ID>`` / ``<content: output of
CALL_ID>``; any other string value holding a marker of the end-to-end
check, a local path or a home directory becomes ``<content>``. Identifiers,
names, sizes and times are kept. To keep the files small, a trace request
keeps the spans of tool calls and model calls (and those carrying a
``codex.*`` event) and the first span of every other name.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from checks import CODEX_TOOL_RESULT, is_digest, parse_events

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


# Substrings that mark content of the end-to-end check, or local paths.
OTLP_MARKERS = ("MARK", "bob", "salary", "payroll", "/root", "/home/", "/tmp/", "/Users/")  # noqa: S108


def _scrub_kvs(kvs: list[dict[str, Any]], tool_result: bool) -> None:
    call_id = next(
        (str((kv.get("value") or {}).get("stringValue")) for kv in kvs if kv["key"] == "call_id"),
        "?",
    )
    for kv in kvs:
        value = kv.get("value") or {}
        if tool_result and kv["key"] in {"arguments", "output"}:
            kv["value"] = {"stringValue": f"<content: {kv['key']} of {call_id}>"}
        elif "stringValue" in value and any(m in value["stringValue"] for m in OTLP_MARKERS):
            kv["value"] = {"stringValue": CONTENT}
        elif "kvlistValue" in value:
            _scrub_kvs(value["kvlistValue"].get("values") or [], tool_result=False)


def _is_tool_result(kvs: list[dict[str, Any]]) -> bool:
    return any(
        kv["key"] == "event.name"
        and (kv.get("value") or {}).get("stringValue") == CODEX_TOOL_RESULT
        for kv in kvs
    )


def _keep(span: dict[str, Any], seen: set[str]) -> bool:
    keys = {kv["key"] for kv in span.get("attributes") or []}
    events = json.dumps(span.get("events") or [])
    name = str(span.get("name"))
    first = name not in seen
    seen.add(name)
    return (
        bool(keys & {"call_id", "tool_name"})
        or '"codex.' in events
        or first
        or (name in {"session_task.turn", "run_turn", "handle_responses"})
    )


def scrub_otlp(body: bytes) -> str:
    """One OTLP/JSON export request (traces or logs), content replaced, as compact JSON."""
    doc = json.loads(body)
    for rl in doc.get("resourceLogs") or []:
        _scrub_kvs((rl.get("resource") or {}).get("attributes") or [], tool_result=False)
        for sl in rl.get("scopeLogs") or []:
            for rec in sl.get("logRecords") or []:
                kvs = rec.get("attributes") or []
                _scrub_kvs(kvs, tool_result=_is_tool_result(kvs))
                if rec.get("body"):
                    rec["body"] = {"stringValue": CONTENT}
    seen: set[str] = set()
    for rs in doc.get("resourceSpans") or []:
        _scrub_kvs((rs.get("resource") or {}).get("attributes") or [], tool_result=False)
        for ss in rs.get("scopeSpans") or []:
            ss["spans"] = [span for span in ss.get("spans") or [] if _keep(span, seen)]
            for span in ss["spans"]:
                _scrub_kvs(span.get("attributes") or [], tool_result=False)
                for ev in span.get("events") or []:
                    kvs = ev.get("attributes") or []
                    _scrub_kvs(kvs, tool_result=_is_tool_result(kvs))
                if (span.get("status") or {}).get("message"):
                    span["status"]["message"] = CONTENT
    out = json.dumps(doc, separators=(",", ":"), sort_keys=True)
    leaks = [m for m in OTLP_MARKERS if m in out]
    if leaks:
        raise SystemExit(f"content left in an OTLP fixture: {leaks}")
    return out + "\n"


def write_otlp(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for signal in ("traces", "logs"):
        lines = (src / f"otlp-{signal}.jsonl").read_bytes().splitlines()
        for i, line in enumerate(lines):
            (dst / f"{signal}-{i:02}.json").write_text(scrub_otlp(line))


def main(argv: list[str]) -> int:
    src, dst, version = Path(argv[1]), Path(argv[2]), argv[3]
    if len(argv) > 4:
        write_otlp(src, Path(argv[4]))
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
