# SPDX-License-Identifier: Apache-2.0
"""Load the captured fixtures, and compute the receiver's documented hashes.

The hash is the one design 0002 documents and ``gateway/src/otlp/mapping.rs``
computes: SHA-256 (base64url) of the RFC 8785 JSON of
``{"attributes": {<key>: <value>}, "events": [...]}`` with the span's content
attributes of one part (request, response, arguments, result). The patterns
below are the OpenInference table of ``gateway/src/otlp/tables.rs``
(Langflow's Phoenix tracer emits OpenInference spans, with no content event).
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue
from undenia.client import content_sha256

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CAPTURES = sorted(p.name for p in FIXTURES.iterdir() if p.is_dir())
STATUS_ERROR = 2
EMPTY = content_sha256(b"")


def _exact(*keys: str) -> Callable[[str], bool]:
    return lambda k: k in keys


def _prefix(*prefixes: str) -> Callable[[str], bool]:
    return lambda k: k.startswith(prefixes)


def _any(*preds: Callable[[str], bool]) -> Callable[[str], bool]:
    return lambda k: any(p(k) for p in preds)


# Content patterns per part, from the receiver's OpenInference table.
PARTS: dict[str, Callable[[str], bool]] = {
    "request": _any(
        _exact("input.value", "llm.invocation_parameters"),
        _prefix("llm.input_messages.", "llm.prompts.", "llm.prompt_template.", "llm.tools."),
        lambda k: k.startswith("embedding.embeddings.") and k.endswith(".embedding.text"),
    ),
    "response": _any(
        _exact("output.value"),
        _prefix("llm.output_messages.", "llm.function_call"),
        lambda k: k.startswith("embedding.embeddings.") and k.endswith(".embedding.vector"),
    ),
    "args": _exact("input.value", "tool_call.function.arguments"),
    "result": _exact("output.value"),
}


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
        d = v.double_value
        return str(int(d)) if d.is_integer() else repr(d)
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
    span_id: bytes
    parent: bytes
    status: int
    status_message: str
    attrs: dict[str, Any]
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    file: str = ""

    @property
    def kind(self) -> str:
        """OpenInference span kind, upper case (Langflow writes component kinds in lower case)."""
        return str(self.attrs.get("openinference.span.kind", "")).upper()

    @property
    def component(self) -> bool:
        """A span of Langflow's own (one per component run), not of LangChain."""
        return "vertex_id" in self.attrs

    @property
    def error(self) -> bool:
        return self.status == STATUS_ERROR

    @property
    def exception_type(self) -> str | None:
        for name, attrs in self.events:
            if name == "exception":
                return str(attrs.get("exception.type"))
        return None

    def content(self, part: str) -> dict[str, Any] | None:
        """The value the receiver hashes for ``part``, or None when there is none."""
        match = PARTS[part]
        attrs = {k: v for k, v in self.attrs.items() if match(k)}
        events = []
        for name, eattrs in self.events:
            kept = {k: v for k, v in eattrs.items() if match(k)}
            if kept:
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
                            status_message=s.status.message,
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
