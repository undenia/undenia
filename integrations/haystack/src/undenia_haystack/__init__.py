# SPDX-License-Identifier: Apache-2.0
"""Undenia connector for Haystack.

Declares every generator run and tool call of Haystack pipelines and agents to
the local Undenia sensor or to the Undenia gateway, as ``llm.request`` /
``llm.response`` and ``mcp.call`` / ``mcp.result`` events. Only hashes of
messages, replies, arguments and results leave the process.

* :func:`enable` — turn the connector on
* :class:`UndeniaTracer` — the tracer, for ``haystack.tracing.enable_tracing``
* :func:`llm_events`, :func:`tool_events`, :func:`approval_event` — the
  mapping, usable on recorded spans
"""

from __future__ import annotations

from ._mapping import (
    DEFAULT_AGENT_ID,
    LOCAL_SERVER,
    DeclaredEvent,
    SpanRecord,
    ToolIdentity,
    approval_event,
    content_hash,
    llm_events,
    tool_events,
    tool_identity,
)
from ._tracer import (
    AGENT_SOURCES,
    ConnectorStats,
    UndeniaSpan,
    UndeniaStrictModeError,
    UndeniaTracer,
    enable,
)
from ._version import __version__

__all__ = [
    "AGENT_SOURCES",
    "DEFAULT_AGENT_ID",
    "LOCAL_SERVER",
    "ConnectorStats",
    "DeclaredEvent",
    "SpanRecord",
    "ToolIdentity",
    "UndeniaSpan",
    "UndeniaStrictModeError",
    "UndeniaTracer",
    "__version__",
    "approval_event",
    "content_hash",
    "enable",
    "llm_events",
    "tool_events",
    "tool_identity",
]
