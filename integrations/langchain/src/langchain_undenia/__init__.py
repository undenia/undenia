# SPDX-License-Identifier: Apache-2.0
"""Undenia connector for LangChain and LangGraph.

Declares every chat model, LLM and tool call of LangChain chains, agents and
LangGraph graphs to the local Undenia sensor or to the Undenia gateway, as
``llm.request`` / ``llm.response`` and ``mcp.call`` / ``mcp.result`` events.
Only hashes of messages, prompts, generations, tool arguments and results
leave the process.

* :class:`UndeniaCallbackHandler`: the callback handler
* :func:`undenia_config`: a ``RunnableConfig`` with the handler, for one-line use
* :func:`enable`: record every LangChain run of the process
* :func:`with_mcp_server`, :func:`get_mcp_tools`: name the MCP server of tools
"""

from __future__ import annotations

from ._config import (
    default_handler,
    disable,
    enable,
    get_mcp_tools,
    undenia_config,
    with_mcp_server,
)
from ._handler import (
    ConnectorStats,
    UndeniaCallbackHandler,
    UndeniaUnavailableError,
    handler_from_env,
)
from ._mapping import DEFAULT_AGENT_ID, LOCAL_SERVER, message_view
from ._version import __version__

__all__ = [
    "DEFAULT_AGENT_ID",
    "LOCAL_SERVER",
    "ConnectorStats",
    "UndeniaCallbackHandler",
    "UndeniaUnavailableError",
    "__version__",
    "default_handler",
    "disable",
    "enable",
    "get_mcp_tools",
    "handler_from_env",
    "message_view",
    "undenia_config",
    "with_mcp_server",
]
