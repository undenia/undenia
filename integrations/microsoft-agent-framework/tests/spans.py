# SPDX-License-Identifier: Apache-2.0
"""Read the captured OTLP fixtures."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Status

FIXTURES = Path(__file__).resolve().parent / "fixtures"
# Captured from the .NET app of dotnet/ (Microsoft.Agents.AI).
DOTNET_FIXTURES = Path(__file__).resolve().parent / "fixtures-dotnet"
# `<release>` holds the default (latest) conventions; `<release>-baseline` the
# v1.36 baseline that Agent Framework 1.15+ falls back to when
# OTEL_SEMCONV_STABILITY_OPT_IN is set without gen_ai_latest_experimental.
ALL = sorted(
    (p.name for p in FIXTURES.iterdir() if p.is_dir()),
    key=lambda v: (tuple(int(x) for x in v.split("-")[0].split(".")), v),
)
VERSIONS = [v for v in ALL if "-" not in v]
BASELINE = [v for v in ALL if v.endswith("-baseline")]


def value(v: AnyValue) -> Any:
    kind = v.WhichOneof("value")
    if kind == "array_value":
        return [value(x) for x in v.array_value.values]
    if kind == "kvlist_value":
        return {kv.key: value(kv.value) for kv in v.kvlist_value.values}
    return getattr(v, kind) if kind else None


@dataclass
class SpanData:
    name: str
    scope: str
    scope_version: str
    span_id: bytes
    parent_span_id: bytes
    attrs: dict[str, Any]
    error: bool
    status_message: str
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    file: str = ""


def load(version: str, root: Path = FIXTURES) -> list[SpanData]:
    out: list[SpanData] = []
    for path in sorted((root / version).glob("*.pb")):
        req = ExportTraceServiceRequest.FromString(path.read_bytes())
        for rs in req.resource_spans:
            for ss in rs.scope_spans:
                for s in ss.spans:
                    out.append(
                        SpanData(
                            name=s.name,
                            scope=ss.scope.name,
                            scope_version=ss.scope.version,
                            span_id=s.span_id,
                            parent_span_id=s.parent_span_id,
                            attrs={a.key: value(a.value) for a in s.attributes},
                            error=s.status.code == Status.STATUS_CODE_ERROR,
                            status_message=s.status.message,
                            events=[
                                (e.name, {a.key: value(a.value) for a in e.attributes})
                                for e in s.events
                            ],
                            file=path.name,
                        )
                    )
    return out


def vtuple(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in version.split("-", maxsplit=1)[0].split("."))
