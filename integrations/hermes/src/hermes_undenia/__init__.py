# SPDX-License-Identifier: Apache-2.0
"""Undenia connector for Hermes Agent (Nous Research).

A Hermes plugin that declares every model call and tool call of the agent to
the local Undenia sensor or to the Undenia gateway, as ``llm.request`` /
``llm.response`` and ``mcp.call`` / ``mcp.result`` events. Only hashes of
prompts, responses, tool arguments and results leave the process.

* :func:`register` — the Hermes plugin entry point (``register(ctx)``)
* :class:`UndeniaPlugin` — the plugin, configurable in code
* :func:`plugin_from_env` — the plugin configured from environment variables
* the ``*_event`` functions — the mapping, usable without Hermes
"""

from __future__ import annotations

import threading
from typing import Any

from ._mapping import (
    DEFAULT_AGENT_ID,
    LOCAL_SERVER,
    DeclaredEvent,
    api_error_event,
    api_request_event,
    api_response_event,
    auxiliary_request_event,
    auxiliary_response_event,
    resolve_agent,
    tool_call_event,
    tool_result_event,
    tool_server,
)
from ._plugin import HOOKS, ConnectorStats, UndeniaPlugin, plugin_from_env
from ._version import __version__

__all__ = [
    "DEFAULT_AGENT_ID",
    "HOOKS",
    "LOCAL_SERVER",
    "ConnectorStats",
    "DeclaredEvent",
    "UndeniaPlugin",
    "__version__",
    "api_error_event",
    "api_request_event",
    "api_response_event",
    "auxiliary_request_event",
    "auxiliary_response_event",
    "get_plugin",
    "plugin_from_env",
    "register",
    "resolve_agent",
    "tool_call_event",
    "tool_result_event",
    "tool_server",
]

_lock = threading.Lock()
_instance: UndeniaPlugin | None = None


def get_plugin() -> UndeniaPlugin:
    """The process-wide plugin, built from the environment on first use."""
    global _instance
    with _lock:
        if _instance is None:
            _instance = plugin_from_env()
        return _instance


def register(ctx: Any) -> None:
    """Hermes plugin entry point: register the Undenia hooks on ``ctx``.

    Hermes calls it once per plugin manager (once per profile on a gateway that
    serves several). Every call shares one :class:`UndeniaPlugin`, which keeps
    one Undenia client per agent.
    """
    get_plugin().register(ctx)
