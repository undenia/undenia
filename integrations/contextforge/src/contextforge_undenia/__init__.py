# SPDX-License-Identifier: Apache-2.0
"""Undenia plugin for ContextForge, the MCP gateway (``mcp-contextforge-gateway``).

Declares every tool invocation that goes through the gateway to the local
Undenia sensor or to the Undenia gateway, as ``mcp.call`` / ``mcp.result``
events. Only hashes of arguments and results leave the process.

* :class:`UndeniaPlugin` — the plugin; name it in ``plugins/config.yaml``
* :func:`tool_call_event`, :func:`tool_result_event`, ... — the mapping,
  usable on recorded hook payloads
"""

from __future__ import annotations

from ._mapping import (
    LOCAL_SERVER,
    CallContext,
    DeclaredEvent,
    ToolIdentity,
    content_hash,
    context_of,
    tool_call_event,
    tool_identity,
    tool_result_event,
)
from ._plugin import STRICT_REFUSAL_CODE, ConnectorStats, UndeniaPlugin
from ._version import __version__

__all__ = [
    "LOCAL_SERVER",
    "STRICT_REFUSAL_CODE",
    "CallContext",
    "ConnectorStats",
    "DeclaredEvent",
    "ToolIdentity",
    "UndeniaPlugin",
    "__version__",
    "content_hash",
    "context_of",
    "tool_call_event",
    "tool_identity",
    "tool_result_event",
]
