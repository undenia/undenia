# SPDX-License-Identifier: Apache-2.0
"""Undenia connector for LlamaIndex.

Declares every LLM call and tool call of LlamaIndex agents, workflows, query
engines and chat engines to the local Undenia sensor or to the Undenia
gateway, as ``llm.request`` / ``llm.response`` and ``mcp.call`` /
``mcp.result`` events, through LlamaIndex's instrumentation module (an event
handler and a span handler on the root dispatcher). Only hashes of messages,
prompts, answers, tool arguments and results leave the process.

* :func:`enable`: record every LlamaIndex call of the process (one line)
* :class:`UndeniaRecorder`: the recorder, to configure or attach by hand
* :func:`undenia_agent`: name the agent of the calls made in a block
* :func:`with_mcp_server`: name the MCP server of tools
"""

from __future__ import annotations

try:
    import llama_index.core  # noqa: F401
except ImportError as exc:  # pragma: no cover - depends on the environment
    raise ImportError(
        "llama-index-instrumentation-undenia records LlamaIndex: install llama-index-core "
        "(>= 0.13, < 0.15) next to it, for example `pip install llama-index`."
    ) from exc

from ._mapping import DEFAULT_AGENT_ID, LOCAL_SERVER, message_view
from ._recorder import (
    ConnectorStats,
    UndeniaEventHandler,
    UndeniaRecorder,
    UndeniaSpanHandler,
    recorder_from_env,
)
from ._setup import default_recorder, disable, enable, undenia_agent, with_mcp_server
from ._version import __version__

__all__ = [
    "DEFAULT_AGENT_ID",
    "LOCAL_SERVER",
    "ConnectorStats",
    "UndeniaEventHandler",
    "UndeniaRecorder",
    "UndeniaSpanHandler",
    "__version__",
    "default_recorder",
    "disable",
    "enable",
    "message_view",
    "recorder_from_env",
    "undenia_agent",
    "with_mcp_server",
]
