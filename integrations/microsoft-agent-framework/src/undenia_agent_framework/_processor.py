# SPDX-License-Identifier: Apache-2.0
"""Name the agent on every model and tool span of a Microsoft Agent Framework run.

The Undenia receiver names the agent of a model or tool call from the span's
own ``gen_ai.agent.id`` / ``gen_ai.agent.name``, else from its nearest
ancestor *in the same OTLP request*. Agent Framework only names the agent on
the ``invoke_agent`` span, which ends (and is exported) last: in a run longer
than one export batch (5 s by default), the ``chat`` and ``execute_tool``
spans reach the gateway before it and fall back to ``service.name``.

:class:`AgentIdentityProcessor` copies the agent identity of the enclosing
span onto every span started inside it, so each span carries it whatever the
export order. Agent Framework sets a span's attributes just *after* starting
it, so the processor reads the parent's attributes, live, when the child
starts (by then the parent's are set). It only adds ``gen_ai.agent.id`` /
``gen_ai.agent.name`` where the span has neither; it never reads or copies
content.
"""

from __future__ import annotations

import threading
from collections import OrderedDict

from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor

AGENT_ID = "gen_ai.agent.id"
AGENT_NAME = "gen_ai.agent.name"
# Agent spans name their own agent (Agent Framework sets it right after start).
AGENT_SPAN_PREFIX = "invoke_agent"
MAX_LABEL_BYTES = 256
DEFAULT_CAPACITY = 10_000

_Key = tuple[int, int]


def _cut(value: str) -> str:
    return value.encode()[:MAX_LABEL_BYTES].decode(errors="ignore")


def identity_of(span: ReadableSpan) -> dict[str, str]:
    """The agent id and name a span carries, if any (labels cut to 256 bytes)."""
    attrs = span.attributes or {}
    out: dict[str, str] = {}
    for key in (AGENT_ID, AGENT_NAME):
        value = attrs.get(key)
        if isinstance(value, str) and value:
            out[key] = _cut(value)
    return out


class AgentIdentityProcessor(SpanProcessor):
    """Copy the agent identity of an Agent Framework run onto the spans inside it.

    Add it to the tracer provider *before* the exporting span processor.
    Spans of other instrumentations (an HTTP client inside a tool, for
    example) get the identity too when they start inside a run: the receiver
    ignores spans that are neither model nor tool calls. ``invoke_agent``
    spans are left alone: a nested agent names itself.

    ``capacity`` bounds the number of open spans remembered (oldest dropped
    first); every failure is counted in :attr:`errors` and never raised.
    """

    def __init__(self, capacity: int = DEFAULT_CAPACITY) -> None:
        self._capacity = max(1, capacity)
        self._open: OrderedDict[_Key, Span] = OrderedDict()
        self._lock = threading.Lock()
        self.errors = 0

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        try:
            self._on_start(span)
        except Exception:
            self.errors += 1

    def _on_start(self, span: Span) -> None:
        parent = span.parent
        if (
            parent is not None
            and not span.name.startswith(AGENT_SPAN_PREFIX)
            and not identity_of(span)
        ):
            with self._lock:
                enclosing = self._open.get((parent.trace_id, parent.span_id))
            if enclosing is not None:
                found = identity_of(enclosing)
                if found:
                    span.set_attributes(found)
        ctx = span.get_span_context()
        with self._lock:
            self._open[(ctx.trace_id, ctx.span_id)] = span
            while len(self._open) > self._capacity:
                self._open.popitem(last=False)

    def on_end(self, span: ReadableSpan) -> None:
        try:
            ctx = span.get_span_context()
            if ctx is not None:
                with self._lock:
                    self._open.pop((ctx.trace_id, ctx.span_id), None)
        except Exception:
            self.errors += 1

    def shutdown(self) -> None:
        with self._lock:
            self._open.clear()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True

    @property
    def open_spans(self) -> int:
        """Number of open spans remembered."""
        with self._lock:
            return len(self._open)
