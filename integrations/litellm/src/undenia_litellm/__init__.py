# SPDX-License-Identifier: Apache-2.0
"""Undenia connector for LiteLLM.

Declares every model call and MCP tool call handled by LiteLLM (SDK or proxy)
to the local Undenia sensor or to the Undenia gateway, as ``llm.request`` /
``llm.response`` and ``mcp.call`` / ``mcp.result`` events. Only hashes of
prompts, responses, arguments and results leave the process.

* :class:`UndeniaLogger` — the LiteLLM callback
* ``proxy_handler_instance`` — a logger configured from environment variables,
  for ``litellm_settings: callbacks:`` in the proxy ``config.yaml``
* :func:`build_events` — the mapping, usable without LiteLLM
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

from ._mapping import DeclaredEvent, build_events, resolve_agent
from ._version import __version__

if TYPE_CHECKING:
    from ._logger import ConnectorStats, UndeniaLogger

__all__ = [
    "ConnectorStats",
    "DeclaredEvent",
    "UndeniaLogger",
    "__version__",
    "build_events",
    "logger_from_env",
    "proxy_handler_instance",
    "resolve_agent",
]

_lock = threading.Lock()
_instance: Any = None


def __getattr__(name: str) -> Any:
    # LiteLLM is imported only when the logger is used, so that the mapping
    # can be imported (and tested) without it.
    if name in {"UndeniaLogger", "ConnectorStats", "logger_from_env"}:
        from . import _logger  # noqa: PLC0415 - lazy: LiteLLM is heavy to import

        return getattr(_logger, name)
    if name == "proxy_handler_instance":
        global _instance
        with _lock:
            if _instance is None:
                from ._logger import logger_from_env  # noqa: PLC0415 - lazy, see above

                _instance = logger_from_env()
            return _instance
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
