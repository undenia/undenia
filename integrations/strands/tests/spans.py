# SPDX-License-Identifier: Apache-2.0
"""Load the captured fixtures, and compute the receiver's documented hashes.

The hash is the one design 0002 documents and ``gateway/src/otlp/mapping.rs``
computes: SHA-256 (base64url) of the RFC 8785 JSON of
``{"attributes": {<key>: <value>}, "events": [{"name", "attributes"}]}`` with
the span's content attributes and content events of one part (request,
response, arguments, result), events in span order. The tables below are the
GenAI table of ``gateway/src/otlp/tables.rs`` (exact names only: Strands uses
no prefixed key).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue
from undenia.client import content_sha256

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CAPTURES = sorted(p.name for p in FIXTURES.iterdir() if p.is_dir())
STATUS_ERROR = 2

# (content attributes, content events) per part, from the receiver's GenAI table.
PARTS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "request": (
        ("gen_ai.input.messages", "gen_ai.system_instructions", "gen_ai.tool.definitions"),
        (
            "gen_ai.content.prompt",
            "gen_ai.system.message",
            "gen_ai.user.message",
            "gen_ai.assistant.message",
            "gen_ai.tool.message",
        ),
    ),
    "response": (("gen_ai.output.messages",), ("gen_ai.content.completion", "gen_ai.choice")),
    "args": (("gen_ai.tool.call.arguments", "tool_arguments"), ("gen_ai.tool.message",)),
    "result": (("gen_ai.tool.call.result", "tool_response"), ("gen_ai.choice",)),
    # Fallback of a tool call whose span has none of the "args" content
    # (Strands Python before 1.51, latest conventions: messages in
    # `gen_ai.client.inference.operation.details` events).
    "args_fallback": (("gen_ai.input.messages",), ()),
    "result_fallback": (("gen_ai.output.messages",), ()),
}
EMPTY = content_sha256(b"")


def to_json(v: AnyValue) -> Any:
    """The receiver's JSON form of an ``AnyValue`` (enough for Strands' values)."""
    kind = v.WhichOneof("value")
    if kind == "string_value":
        return v.string_value
    if kind == "bool_value":
        return v.bool_value
    if kind == "int_value":
        n = v.int_value
        return n if abs(n) <= 2**53 - 1 else str(n)
    if kind == "double_value":
        d = v.double_value
        return str(int(d)) if d.is_integer() else repr(d)
    if kind == "array_value":
        return [to_json(x) for x in v.array_value.values]
    if kind == "kvlist_value":
        return {kv.key: to_json(kv.value) for kv in v.kvlist_value.values}
    if kind == "bytes_value":
        import base64

        return base64.b64encode(v.bytes_value).decode()
    return None


@dataclass
class SpanData:
    name: str
    span_id: bytes
    parent: bytes
    status: int
    attrs: dict[str, Any]
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    file: str = ""

    @property
    def operation(self) -> str:
        return str(self.attrs.get("gen_ai.operation.name", ""))

    @property
    def error(self) -> bool:
        return self.status == STATUS_ERROR

    def content(self, part: str) -> dict[str, Any] | None:
        """The value the receiver hashes for ``part``, or None when there is none.

        A tool span without arguments of its own falls back to its messages
        (``args_fallback`` / ``result_fallback``), as the receiver does.
        """
        value = self.own_content(part)
        if value is None and part in ("args", "result") and self.own_content("args") is None:
            value = self.own_content(f"{part}_fallback")
        return value

    def own_content(self, part: str) -> dict[str, Any] | None:
        """The content of ``part`` alone, without fallback."""
        keys, names = PARTS[part]
        attrs = {k: v for k, v in self.attrs.items() if k in keys}
        events = []
        for name, eattrs in self.events:
            whole = name in names
            kept = {k: v for k, v in eattrs.items() if whole or k in keys}
            if whole or kept:
                events.append({"name": name, "attributes": kept})
        if not attrs and not events:
            return None
        return {"attributes": attrs, "events": events}

    def hash(self, part: str) -> str:
        value = self.content(part)
        return EMPTY if value is None else content_sha256(value)


def load(capture: str) -> list[SpanData]:
    """Every span of a capture, in export order."""
    out = []
    for path in sorted((FIXTURES / capture).glob("*.pb")):
        req = ExportTraceServiceRequest.FromString(path.read_bytes())
        for rs in req.resource_spans:
            for ss in rs.scope_spans:
                for s in ss.spans:
                    out.append(
                        SpanData(
                            name=s.name,
                            span_id=s.span_id,
                            parent=s.parent_span_id,
                            status=s.status.code,
                            attrs={kv.key: to_json(kv.value) for kv in s.attributes},
                            events=[
                                (e.name, {kv.key: to_json(kv.value) for kv in e.attributes})
                                for e in s.events
                            ],
                            file=path.name,
                        )
                    )
    return out


def resource(capture: str) -> dict[str, Any]:
    path = next(iter(sorted((FIXTURES / capture).glob("*.pb"))))
    req = ExportTraceServiceRequest.FromString(path.read_bytes())
    return {kv.key: to_json(kv.value) for kv in req.resource_spans[0].resource.attributes}


def versions(capture: str) -> dict[str, str]:
    data: dict[str, str] = json.loads((FIXTURES / capture / "versions.json").read_text())
    return data
