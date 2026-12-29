# SPDX-License-Identifier: Apache-2.0
"""Load the captured fixtures, and compute the receiver's documented hashes.

The hash is the one design 0002 documents and ``gateway/src/otlp/mapping.rs``
computes: SHA-256 (base64url) of the RFC 8785 JSON of ``{"attributes": {<key>:
<value>}, "events": []}`` with the span's content attributes of one part
(request, response, arguments, result). :data:`PARTS` is the Vercel AI SDK
table of ``gateway/src/otlp/tables.rs``: VoltAgent runs its models through the
AI SDK.
"""

from __future__ import annotations

import base64
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue
from undenia.client import content_sha256

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CAPTURES = sorted(p.name for p in FIXTURES.iterdir() if p.is_dir())
STATUS_ERROR = 2

# (exact keys, key prefixes) per part: the receiver's Vercel AI SDK table.
PARTS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "request": (("ai.prompt", "ai.value", "ai.values", "ai.schema"), ("ai.prompt.",)),
    "response": (
        (
            "ai.response.text",
            "ai.response.toolCalls",
            "ai.response.object",
            "ai.response.reasoning",
        ),
        (),
    ),
    "args": (("ai.toolCall.args", "ai.toolCall.input"), ()),
    "result": (("ai.toolCall.result", "ai.toolCall.output"), ()),
}
MODEL_CALLS = {
    "ai.generateText.doGenerate",
    "ai.streamText.doStream",
    "ai.generateObject.doGenerate",
    "ai.streamObject.doStream",
}
EMPTY = content_sha256(b"")


def to_json(v: AnyValue) -> Any:
    """The receiver's JSON form of an ``AnyValue``."""
    kind = v.WhichOneof("value")
    if kind == "string_value":
        return v.string_value
    if kind == "bool_value":
        return v.bool_value
    if kind == "int_value":
        n = v.int_value
        return n if abs(n) <= 2**53 - 1 else str(n)
    if kind == "double_value":
        return str(int(v.double_value)) if v.double_value.is_integer() else repr(v.double_value)
    if kind == "array_value":
        return [to_json(x) for x in v.array_value.values]
    if kind == "kvlist_value":
        return {kv.key: to_json(kv.value) for kv in v.kvlist_value.values}
    if kind == "bytes_value":
        return base64.b64encode(v.bytes_value).decode()
    return None


@dataclass
class SpanData:
    name: str
    scope: str
    span_id: bytes
    parent: bytes
    status: int
    attrs: dict[str, Any]
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    @property
    def operation(self) -> str:
        return str(self.attrs.get("ai.operationId", ""))

    @property
    def agent(self) -> str:
        return str(self.attrs.get("ai.telemetry.functionId", ""))

    @property
    def error(self) -> bool:
        return self.status == STATUS_ERROR

    @property
    def is_model_call(self) -> bool:
        return self.operation in MODEL_CALLS

    @property
    def is_tool_call(self) -> bool:
        return self.operation == "ai.toolCall"

    def content(self, part: str) -> dict[str, Any] | None:
        """The value the receiver hashes for ``part``, or None when there is none."""
        exact, prefixes = PARTS[part]
        attrs = {k: v for k, v in self.attrs.items() if k in exact or k.startswith(prefixes)}
        return {"attributes": attrs, "events": []} if attrs else None

    def hash(self, part: str) -> str:
        value = self.content(part)
        return EMPTY if value is None else content_sha256(value)


def parse(bodies: Iterable[bytes]) -> list[SpanData]:
    """Every span of some OTLP requests, in export order."""
    out = []
    for body in bodies:
        req = ExportTraceServiceRequest.FromString(body)
        for rs in req.resource_spans:
            for ss in rs.scope_spans:
                for s in ss.spans:
                    out.append(
                        SpanData(
                            name=s.name,
                            scope=ss.scope.name,
                            span_id=s.span_id,
                            parent=s.parent_span_id,
                            status=s.status.code,
                            attrs={kv.key: to_json(kv.value) for kv in s.attributes},
                            events=[
                                (e.name, {kv.key: to_json(kv.value) for kv in e.attributes})
                                for e in s.events
                            ],
                        )
                    )
    return out


def load(capture: str) -> list[SpanData]:
    """Every span of a capture, in export order."""
    return parse(path.read_bytes() for path in sorted((FIXTURES / capture).glob("*.pb")))


def service(capture: str) -> str:
    path = min((FIXTURES / capture).glob("*.pb"))
    req = ExportTraceServiceRequest.FromString(path.read_bytes())
    attrs = {kv.key: to_json(kv.value) for kv in req.resource_spans[0].resource.attributes}
    return str(attrs["service.name"])
