# SPDX-License-Identifier: Apache-2.0
"""Attribute sets of captured spans, for the weekly canary's diff.

For every span: its convention (``gen_ai`` operation, OpenInference span
kind, or ``other``), the instrumentation scope, the attribute keys (list
indexes replaced by ``N``: ``llm.input_messages.0.message.role`` becomes
``llm.input_messages.N.message.role``) and the event names. Spans of the
same scope and convention are merged. The result is stable across runs of
the same versions, so a diff against the committed ``attributes.json``
shows what a new framework release changed.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

INDEX_RE = re.compile(r"\.[0-9]+(?=\.|$)")


def _str_attr(attrs: Any, key: str) -> str | None:
    for kv in attrs:
        if kv.key == key and kv.value.WhichOneof("value") == "string_value":
            return str(kv.value.string_value)
    return None


def convention(attrs: Any) -> str:
    if (kind := _str_attr(attrs, "openinference.span.kind")) is not None:
        return f"openinference:{kind}"
    if (op := _str_attr(attrs, "gen_ai.operation.name")) is not None:
        return f"gen_ai:{op}"
    if _str_attr(attrs, "gen_ai.system") or _str_attr(attrs, "gen_ai.provider.name"):
        return "gen_ai:(no operation)"
    return "other"


def summarize(bodies: list[bytes]) -> dict[str, dict[str, list[str]]]:
    merged: dict[str, dict[str, set[str]]] = {}
    for body in bodies:
        req = ExportTraceServiceRequest.FromString(body)
        for rs in req.resource_spans:
            for ss in rs.scope_spans:
                for span in ss.spans:
                    key = f"{ss.scope.name or '(no scope)'} {convention(span.attributes)}"
                    entry = merged.setdefault(key, {"attributes": set(), "events": set()})
                    entry["attributes"].update(INDEX_RE.sub(".N", kv.key) for kv in span.attributes)
                    entry["events"].update(ev.name for ev in span.events)
    return {
        k: {"attributes": sorted(v["attributes"]), "events": sorted(v["events"])}
        for k, v in sorted(merged.items())
    }


def summarize_dir(d: Path) -> dict[str, dict[str, list[str]]]:
    return summarize([f.read_bytes() for f in sorted(d.glob("*.pb"))])


def dump(summary: dict[str, dict[str, list[str]]]) -> str:
    return json.dumps(summary, indent=2, sort_keys=True) + "\n"
