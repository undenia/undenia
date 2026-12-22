# SPDX-License-Identifier: Apache-2.0
"""Undenia plugin for Google's Agent Development Kit (ADK).

Declares every model call and tool call of an ADK runner to the local
Undenia sensor or to the Undenia gateway, as ``llm.request`` /
``llm.response`` and ``mcp.call`` / ``mcp.result`` events. Only hashes of
prompts, responses, arguments and results leave the process.

* :class:`UndeniaPlugin` — the plugin; register it on the ``App`` or ``Runner``
* :func:`request_event`, :func:`response_event`, :func:`tool_call_event`, ... —
  the mapping, usable on recorded callback arguments
"""

from __future__ import annotations

from ._mapping import (
    LOCAL_SERVER,
    CallContext,
    DeclaredEvent,
    ToolIdentity,
    content_hash,
    context_of,
    model_error_event,
    request_event,
    response_event,
    tool_call_event,
    tool_identity,
    tool_result_event,
)
from ._plugin import (
    STRICT_MODEL_REFUSAL,
    STRICT_REFUSAL_CODE,
    STRICT_TOOL_REFUSAL,
    ConnectorStats,
    UndeniaPlugin,
)
from ._version import __version__

__all__ = [
    "LOCAL_SERVER",
    "STRICT_MODEL_REFUSAL",
    "STRICT_REFUSAL_CODE",
    "STRICT_TOOL_REFUSAL",
    "CallContext",
    "ConnectorStats",
    "DeclaredEvent",
    "ToolIdentity",
    "UndeniaPlugin",
    "__version__",
    "content_hash",
    "context_of",
    "model_error_event",
    "request_event",
    "response_event",
    "tool_call_event",
    "tool_identity",
    "tool_result_event",
]
