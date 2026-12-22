# SPDX-License-Identifier: Apache-2.0
"""Rebuild real SDK span data objects from ``fixtures/spans.json``."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from agents.tracing import span_data as sd

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "spans.json"


@cache
def _raw() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FIXTURES.read_text())
    return data


class RecordedModel:
    """Stands for a recorded pydantic object (``openai.types.responses.Response``).

    The recorded JSON is replayed as is, whatever the installed openai version.
    """

    def __init__(self, value: dict[str, Any]) -> None:
        self._value = value
        self.id = value.get("id")
        self.model = value.get("model")

    def model_dump(self, mode: str = "python") -> dict[str, Any]:
        return self._value


def _value(value: Any) -> Any:
    if isinstance(value, dict):
        if "__pydantic__" in value:
            return RecordedModel(value["value"])
        return {k: _value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_value(v) for v in value]
    return value


@dataclass
class RecordedSpan:
    """Duck-typed ``agents.tracing.Span`` holding real span data."""

    span_data: Any
    trace_id: str
    span_id: str
    parent_id: str | None
    started_at: str | None
    ended_at: str | None
    error: Any = None
    extra: dict[str, Any] = field(default_factory=dict)


def build_span_data(cls_name: str, attrs: dict[str, Any]) -> Any:
    cls = getattr(sd, cls_name)
    obj = cls.__new__(cls)
    for slot in getattr(cls, "__slots__", ()):
        setattr(obj, slot, None)
    for key, value in attrs.items():
        setattr(obj, key, _value(value))
    return obj


def scenario(name: str) -> tuple[str | None, list[RecordedSpan]]:
    """(workflow name, spans in the order they ended) of a recorded scenario."""
    raw = _raw()["scenarios"][name]
    spans = [
        RecordedSpan(
            span_data=build_span_data(s["class"], s["attrs"]),
            trace_id=s["trace_id"],
            span_id=s["span_id"],
            parent_id=s["parent_id"],
            started_at=s["started_at"],
            ended_at=s["ended_at"],
            error=s["error"],
        )
        for s in raw["spans"]
    ]
    return raw["workflow"], spans


def scenario_names() -> list[str]:
    return sorted(_raw()["scenarios"])


@dataclass
class FakeTrace:
    trace_id: str
    name: str | None


def replay(processor: Any, name: str) -> list[RecordedSpan]:
    """Feed a recorded scenario to a processor: trace start, span starts, span ends, trace end."""
    workflow, spans = scenario(name)
    trace = FakeTrace(spans[0].trace_id, workflow)
    processor.on_trace_start(trace)
    for span in sorted(spans, key=lambda s: s.started_at or ""):
        processor.on_span_start(span)
    for span in spans:
        processor.on_span_end(span)
    processor.on_trace_end(trace)
    return spans
