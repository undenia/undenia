# SPDX-License-Identifier: Apache-2.0
"""Name the agent on every span of a Pydantic AI run.

The Undenia receiver names the agent of a model or tool call from the span's
own ``gen_ai.agent.name``, else from its nearest ancestor *in the same OTLP
request*. Pydantic AI 1.0 to 1.73 only names the agent on the run span, which
ends (and is exported) last: in a run longer than one export batch, the model
and tool calls reach the gateway before the run span and fall back to
``service.name``. Pydantic AI 1.0 names it ``agent_name`` only, which the
receiver does not read at all.

:class:`AgentNameProcessor` copies the agent name of a run span onto every
span started inside it, when the span starts, so each span carries it
whatever the export order. It only adds ``gen_ai.agent.name`` where Pydantic
AI did not set it; it never reads or copies content.
"""

from __future__ import annotations

import threading
from collections import OrderedDict

from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor

AGENT_NAME = "gen_ai.agent.name"
# Pydantic AI 1.0 names the agent of its run span with this attribute only.
LEGACY_AGENT_NAME = "agent_name"
SCOPE = "pydantic-ai"
MAX_NAME_BYTES = 256
DEFAULT_CAPACITY = 10_000

_Key = tuple[int, int]


def _name_of(span: Span) -> str | None:
    attrs = span.attributes or {}
    keys = [AGENT_NAME]
    scope = span.instrumentation_scope
    if scope is not None and scope.name == SCOPE:
        keys.append(LEGACY_AGENT_NAME)
    for key in keys:
        value = attrs.get(key)
        if isinstance(value, str) and value:
            return value.encode()[:MAX_NAME_BYTES].decode(errors="ignore")
    return None


class AgentNameProcessor(SpanProcessor):
    """Copy the agent name of a Pydantic AI run onto the spans started inside it.

    Add it to the tracer provider *before* the exporting span processor.
    Spans of other instrumentations (an HTTP client inside a tool, for
    example) get the name too when they start inside a run: the receiver
    ignores spans that are neither model nor tool calls.

    ``capacity`` bounds the number of open spans remembered (oldest dropped
    first); every failure is counted in :attr:`errors` and never raised.
    """

    def __init__(self, capacity: int = DEFAULT_CAPACITY) -> None:
        self._capacity = max(1, capacity)
        self._names: OrderedDict[_Key, str] = OrderedDict()
        self._lock = threading.Lock()
        self.errors = 0

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        try:
            self._on_start(span)
        except Exception:
            self.errors += 1

    def _on_start(self, span: Span) -> None:
        name = _name_of(span)
        if name is None and span.parent is not None:
            with self._lock:
                name = self._names.get((span.parent.trace_id, span.parent.span_id))
        if name is None:
            return
        if AGENT_NAME not in (span.attributes or {}):
            span.set_attribute(AGENT_NAME, name)
        ctx = span.get_span_context()
        with self._lock:
            self._names[(ctx.trace_id, ctx.span_id)] = name
            while len(self._names) > self._capacity:
                self._names.popitem(last=False)

    def on_end(self, span: ReadableSpan) -> None:
        try:
            ctx = span.get_span_context()
            if ctx is not None:
                with self._lock:
                    self._names.pop((ctx.trace_id, ctx.span_id), None)
        except Exception:
            self.errors += 1

    def shutdown(self) -> None:
        with self._lock:
            self._names.clear()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True

    @property
    def open_spans(self) -> int:
        """Number of open spans remembered."""
        with self._lock:
            return len(self._names)
