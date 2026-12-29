# SPDX-License-Identifier: Apache-2.0
"""Undenia connector for DSPy.

Declares every language model call and tool call of DSPy programs to the local
Undenia sensor or to the Undenia gateway, as ``llm.request`` /
``llm.response`` and ``mcp.call`` / ``mcp.result`` events. Only hashes of
prompts, answers, arguments and results leave the process.

* :func:`enable`, :func:`disable` — turn the connector on and off
* :class:`UndeniaCallback` — the callback, for ``dspy.configure``
* :func:`llm_events`, :func:`tool_events` — the mapping, usable on recorded calls
"""

from __future__ import annotations

from ._callback import ConnectorStats, UndeniaCallback, disable, enable
from ._mapping import (
    DEFAULT_AGENT_ID,
    LOCAL_SERVER,
    CallRecord,
    DeclaredEvent,
    content_hash,
    llm_events,
    tool_events,
)
from ._version import __version__

__all__ = [
    "DEFAULT_AGENT_ID",
    "LOCAL_SERVER",
    "CallRecord",
    "ConnectorStats",
    "DeclaredEvent",
    "UndeniaCallback",
    "__version__",
    "content_hash",
    "disable",
    "enable",
    "llm_events",
    "tool_events",
]
