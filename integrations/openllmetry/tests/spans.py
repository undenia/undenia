# SPDX-License-Identifier: Apache-2.0
"""Load the captured fixtures, and compute the receiver's documented hashes.

The fixtures are those of the receiver's capture harness
(``gateway/tests/fixtures/otlp/openllmetry-*``, captured by
``gateway/tests/otlp/capture/capture.py``). The hash is the one design 0002
documents and ``gateway/src/otlp/mapping.rs`` computes: SHA-256 (base64url)
of the RFC 8785 JSON of ``{"attributes": {<key>: <value>}, "events":
[{"name", "attributes"}]}`` with the span's content attributes and content
events of one part (request, response, arguments, result), events in span
order. :data:`PARTS` is the GenAI table of ``gateway/src/otlp/tables.rs``.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import StatusCode
from undenia.client import content_sha256

REPO = Path(__file__).resolve().parents[3]
FIXTURES = REPO / "gateway" / "tests" / "fixtures" / "otlp"
CAPTURES = sorted(p.name for p in FIXTURES.glob("openllmetry-*") if p.is_dir())
STATUS_ERROR = 2

# (exact keys, key prefixes, whole events) per part: the receiver's GenAI table.
PARTS: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "request": (
        (
            "gen_ai.input.messages",
            "gen_ai.system_instructions",
            "gen_ai.tool.definitions",
            "gen_ai.prompt",
            "gen_ai.embeddings.input",
        ),
        ("gen_ai.prompt.", "llm.request.functions."),
        (
            "gen_ai.content.prompt",
            "gen_ai.system.message",
            "gen_ai.user.message",
            "gen_ai.assistant.message",
            "gen_ai.tool.message",
        ),
    ),
    "response": (
        ("gen_ai.output.messages", "gen_ai.completion"),
        ("gen_ai.completion.",),
        ("gen_ai.content.completion", "gen_ai.choice"),
    ),
    "args": (("gen_ai.tool.call.arguments", "tool_arguments"), (), ("gen_ai.tool.message",)),
    "result": (("gen_ai.tool.call.result", "tool_response"), (), ("gen_ai.choice",)),
}
# Read when the span has no arguments of its own in PARTS (tool spans only).
FALLBACKS: dict[str, tuple[str, ...]] = {
    "args": ("gen_ai.input.messages", "traceloop.entity.input"),
    "result": ("gen_ai.output.messages", "traceloop.entity.output"),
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
        return py_json(v.double_value)
    if kind == "array_value":
        return [to_json(x) for x in v.array_value.values]
    if kind == "kvlist_value":
        return {kv.key: to_json(kv.value) for kv in v.kvlist_value.values}
    if kind == "bytes_value":
        return base64.b64encode(v.bytes_value).decode()
    return None


def py_json(v: Any) -> Any:
    """The receiver's JSON form of an SDK attribute value (live spans)."""
    if isinstance(v, bool | str):
        return v
    if isinstance(v, int):
        return v if abs(v) <= 2**53 - 1 else str(v)
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    if isinstance(v, list | tuple):
        return [py_json(x) for x in v]
    return str(v)


def _matches(key: str, exact: tuple[str, ...], prefixes: tuple[str, ...]) -> bool:
    return key in exact or key.startswith(prefixes)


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
        return str(self.attrs.get("gen_ai.operation.name", ""))

    @property
    def error(self) -> bool:
        return self.status == STATUS_ERROR

    @property
    def is_model_call(self) -> bool:
        return self.operation == "chat" or self.attrs.get("llm.request.type") == "chat"

    @property
    def is_tool_call(self) -> bool:
        """What the receiver maps to ``mcp.call`` / ``mcp.result``."""
        if self.operation:
            return self.operation == "execute_tool"
        if "llm.request.type" in self.attrs:
            return False
        return (
            "gen_ai.tool.name" in self.attrs
            or self.attrs.get("traceloop.span.kind") == "tool"
            # The MCP SDK's own client spans (mcp 2.x), without content.
            or (
                self.scope == "mcp-python-sdk" and self.attrs.get("mcp.method.name") == "tools/call"
            )
        )

    def content(self, part: str) -> dict[str, Any] | None:
        """The value the receiver hashes for ``part``, or None when there is none."""
        value = self._read(PARTS[part])
        if value is None and part in FALLBACKS and self._read(PARTS["args"]) is None:
            return self._read((FALLBACKS[part], (), ()))
        return value

    def _read(
        self, where: tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]
    ) -> dict[str, Any] | None:
        exact, prefixes, names = where
        attrs = {k: v for k, v in self.attrs.items() if _matches(k, exact, prefixes)}
        events = []
        for name, eattrs in self.events:
            whole = name in names
            kept = {k: v for k, v in eattrs.items() if whole or _matches(k, exact, prefixes)}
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


def from_sdk(spans: Iterable[ReadableSpan]) -> list[SpanData]:
    """Live spans (in-memory exporter) in the same form."""
    out = []
    for s in spans:
        ctx = s.context
        parent = s.parent
        out.append(
            SpanData(
                name=s.name,
                scope=s.instrumentation_scope.name if s.instrumentation_scope else "",
                span_id=ctx.span_id.to_bytes(8, "big") if ctx else b"",
                parent=parent.span_id.to_bytes(8, "big") if parent else b"",
                status=STATUS_ERROR if s.status.status_code == StatusCode.ERROR else 0,
                attrs={k: py_json(v) for k, v in (s.attributes or {}).items()},
                events=[
                    (e.name, {k: py_json(v) for k, v in (e.attributes or {}).items()})
                    for e in s.events
                ],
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
