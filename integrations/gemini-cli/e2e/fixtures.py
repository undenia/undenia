# SPDX-License-Identifier: Apache-2.0
"""Turn what ``run.py --capture DIR`` recorded into test fixtures, content replaced.

    uv run --no-sync python e2e/fixtures.py DIR tests/fixtures 0.74.1

- ``requests-gemini-cli-<v>.json``: what Gemini CLI sent to the Gemini API
  (through the gateway). Every instruction, message, function argument,
  function response and tool description is replaced by ``<content>``; the
  structure (paths, roles, part kinds, function names, generation settings)
  is kept.
- ``export-gemini-cli-<v>.json``: the gateway's events, with digests and chain
  links replaced by ``<digest>`` (no high-entropy strings in the repository).
- ``otel-gemini-cli-<v>.json``: attribute *keys* of Gemini CLI's OTLP
  resources, logs and spans, with ``logPrompts`` off and on
  (``checks.summarize_otlp_json``); no value is kept.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from checks import is_digest, parse_events

CONTENT = "<content>"
# Generation settings kept as they are (structure, not content).
CONFIG_KEYS = frozenset(
    {"temperature", "topP", "topK", "maxOutputTokens", "candidateCount", "responseMimeType"}
)


def scrub_part(part: dict[str, Any]) -> dict[str, Any]:
    if "text" in part:
        out: dict[str, Any] = {"text": CONTENT}
        if "thought" in part:
            out["thought"] = part["thought"]
        return out
    if "functionCall" in part:
        return {"functionCall": {"name": part["functionCall"].get("name"), "args": CONTENT}}
    if "functionResponse" in part:
        fr = part["functionResponse"]
        return {"functionResponse": {"name": fr.get("name"), "response": CONTENT}}
    return dict.fromkeys(part, CONTENT)


def scrub_body(body: dict[str, Any]) -> dict[str, Any]:
    tools: list[dict[str, Any]] = []
    for tool in body.get("tools") or []:
        decls = tool.get("functionDeclarations")
        if decls is None:
            tools.append(dict.fromkeys(tool, CONTENT))
            continue
        tools.append(
            {
                "functionDeclarations": [
                    {"name": d.get("name"), "description": CONTENT, "parameters": CONTENT}
                    for d in decls
                ]
            }
        )
    config = body.get("generationConfig") or {}
    return {
        "contents": [
            {"role": c.get("role"), "parts": [scrub_part(p) for p in c.get("parts") or []]}
            for c in body.get("contents") or []
        ],
        "systemInstruction": CONTENT if body.get("systemInstruction") else None,
        "tools": tools,
        "generationConfig": {
            k: (v if k in CONFIG_KEYS else CONTENT) for k, v in sorted(config.items())
        },
        "keys": sorted(body),
    }


def scrub_requests(seen: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"path": item["path"], "body": scrub_body(item["body"])} for item in seen]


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
    (dst / f"requests-gemini-cli-{version}.json").write_text(
        json.dumps(scrub_requests(seen), indent=1) + "\n"
    )
    events = parse_events((src / "export.jsonl").read_bytes())
    (dst / f"export-gemini-cli-{version}.json").write_text(
        json.dumps(scrub_events(events), indent=1, sort_keys=True) + "\n"
    )
    otel = json.loads((src / "otlp.json").read_text())
    (dst / f"otel-gemini-cli-{version}.json").write_text(json.dumps(otel, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
