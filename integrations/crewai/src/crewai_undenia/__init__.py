# SPDX-License-Identifier: Apache-2.0
"""Undenia connector for CrewAI.

Declares every model call and every tool use of every agent in a crew to
the local Undenia sensor or to the Undenia gateway, as ``llm.request`` /
``llm.response`` and ``mcp.call`` / ``mcp.result`` events, on behalf of the
agent ``<crew name>/<agent role>``. Only hashes of messages, responses, tool
arguments and results leave the process.

* ``import crewai_undenia.listener`` — registers a listener configured from
  environment variables (the usual way)
* :class:`UndeniaListener` — the CrewAI event listener, for explicit setup
* :func:`llm_events`, :func:`tool_events` — the mapping, usable without CrewAI
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ._mapping import (
    DEFAULT_AGENT_ID,
    LOCAL_SERVER,
    Context,
    DeclaredEvent,
    llm_events,
    resolve_agent,
    tool_events,
)
from ._version import __version__

if TYPE_CHECKING:
    from ._listener import ConnectorStats, UndeniaListener, listener_from_env

__all__ = [
    "DEFAULT_AGENT_ID",
    "LOCAL_SERVER",
    "ConnectorStats",
    "Context",
    "DeclaredEvent",
    "UndeniaListener",
    "__version__",
    "listener_from_env",
    "llm_events",
    "resolve_agent",
    "tool_events",
    "undenia_litellm_active",
]


def __getattr__(name: str) -> Any:
    # CrewAI is imported only when the listener is used, so that the mapping
    # can be imported (and tested) without it.
    if name in {"UndeniaListener", "ConnectorStats", "listener_from_env", "undenia_litellm_active"}:
        from . import _listener  # noqa: PLC0415 - lazy: CrewAI is heavy to import

        return getattr(_listener, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
