# SPDX-License-Identifier: Apache-2.0
"""One-line set-up helpers: a ``RunnableConfig``, a process-wide switch, MCP tool tagging."""

from __future__ import annotations

import threading
from collections.abc import Iterable, Mapping
from contextvars import ContextVar
from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import merge_configs
from langchain_core.tools import BaseTool
from langchain_core.tracers.context import register_configure_hook

from ._handler import UndeniaCallbackHandler, handler_from_env

__all__ = [
    "default_handler",
    "disable",
    "enable",
    "get_mcp_tools",
    "undenia_config",
    "with_mcp_server",
]

_lock = threading.Lock()
_default: UndeniaCallbackHandler | None = None
_enabled: UndeniaCallbackHandler | None = None


def default_handler() -> UndeniaCallbackHandler:
    """The process-wide handler built from environment variables (see :func:`handler_from_env`)."""
    global _default
    with _lock:
        if _default is None:
            _default = handler_from_env()
        return _default


def undenia_config(
    agent_id: str | None = None,
    *,
    handler: UndeniaCallbackHandler | None = None,
    config: RunnableConfig | None = None,
    agent_name: str | None = None,
) -> RunnableConfig:
    """A ``RunnableConfig`` that records the run with Undenia, for one-line use::

        graph.invoke(inputs, config=undenia_config("billing-agent"))

    ``handler`` defaults to :func:`default_handler`. ``agent_id`` (and
    ``agent_name``) are set as ``metadata["undenia_agent_id"]``, which every
    model and tool run of the graph inherits. ``config`` is merged in (its
    callbacks are kept).
    """
    extra: dict[str, Any] = {"callbacks": [handler or default_handler()]}
    metadata: dict[str, Any] = {}
    if agent_id:
        metadata["undenia_agent_id"] = agent_id
    if agent_name:
        metadata["undenia_agent_name"] = agent_name
    if metadata:
        extra["metadata"] = metadata
    return merge_configs(config, cast(RunnableConfig, extra))


class _EnabledHandler:
    """Looks like a ``ContextVar`` to LangChain's configure hook, but is process-wide.

    A real ``ContextVar`` set in one thread is not seen by threads started
    afterwards; LangChain only calls ``.get()`` on the hook's variable.
    """

    def get(self, default: object = None) -> UndeniaCallbackHandler | None:
        return _enabled


_hook_registered = False


def enable(handler: UndeniaCallbackHandler | None = None) -> UndeniaCallbackHandler:
    """Record every LangChain run of this process, without passing callbacks anywhere.

    ``handler`` defaults to :func:`default_handler`. Returns the handler in
    use. Runs that also get the same handler in their config record each
    call once; a different handler records it a second time.
    """
    global _enabled, _hook_registered
    chosen = handler or default_handler()
    with _lock:
        _enabled = chosen
        if not _hook_registered:
            register_configure_hook(
                cast(ContextVar[Any | None], _EnabledHandler()), inheritable=True
            )
            _hook_registered = True
    return chosen


def disable() -> None:
    """Stop :func:`enable`. The handler is flushed; it stays usable."""
    global _enabled
    with _lock:
        handler, _enabled = _enabled, None
    if handler is not None:
        handler.flush()


def with_mcp_server(tools: Iterable[BaseTool], server: str) -> list[BaseTool]:
    """Mark LangChain tools as coming from the MCP server ``server``.

    Their ``mcp.call`` / ``mcp.result`` events then carry ``server`` instead
    of ``langchain:local``. Sets ``metadata["undenia_mcp_server"]`` on each
    tool, in place, and returns the tools.
    """
    if not server:
        raise ValueError("server must not be empty")
    out = []
    for tool in tools:
        tool.metadata = {**(tool.metadata or {}), "undenia_mcp_server": server}
        out.append(tool)
    return out


async def get_mcp_tools(client: Any) -> list[BaseTool]:
    """All tools of a ``langchain_mcp_adapters`` ``MultiServerMCPClient``, marked with their server.

    Use it instead of ``await client.get_tools()``::

        tools = await get_mcp_tools(MultiServerMCPClient({...}))
    """
    connections = getattr(client, "connections", None)
    if not isinstance(connections, Mapping):
        raise TypeError("expected a MultiServerMCPClient (with a `connections` mapping)")
    tools: list[BaseTool] = []
    for server in connections:
        tools.extend(with_mcp_server(await client.get_tools(server_name=server), str(server)))
    return tools
