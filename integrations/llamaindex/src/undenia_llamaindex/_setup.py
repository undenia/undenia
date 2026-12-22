# SPDX-License-Identifier: Apache-2.0
"""One-line set-up helpers: a process-wide switch, agent naming, MCP tool tagging."""

from __future__ import annotations

import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, TypeVar

from llama_index.core.instrumentation.dispatcher import (  # type: ignore[attr-defined]
    active_instrument_tags,
    instrument_tags,
)

from ._mapping import TAG_AGENT_ID, TAG_AGENT_NAME
from ._recorder import MCP_SERVER_ATTR, UndeniaRecorder, recorder_from_env

__all__ = [
    "default_recorder",
    "disable",
    "enable",
    "undenia_agent",
    "with_mcp_server",
]

_lock = threading.Lock()
_default: UndeniaRecorder | None = None
_enabled: UndeniaRecorder | None = None

T = TypeVar("T")


def default_recorder() -> UndeniaRecorder:
    """The process-wide recorder, built from environment variables (:func:`recorder_from_env`)."""
    global _default
    with _lock:
        if _default is None:
            _default = recorder_from_env()
        return _default


def enable(recorder: UndeniaRecorder | None = None) -> UndeniaRecorder:
    """Record every LlamaIndex LLM call and tool call of this process.

    Attaches ``recorder`` (default: :func:`default_recorder`) to LlamaIndex's
    root dispatcher, which every other dispatcher propagates to. Calling it
    again with another recorder replaces the first one. Returns the recorder in use.
    """
    global _enabled
    chosen = recorder or default_recorder()
    with _lock:
        previous, _enabled = _enabled, chosen
    if previous is not None and previous is not chosen:
        previous.detach()
    return chosen.attach()


def disable() -> None:
    """Stop :func:`enable`. The recorder is detached and flushed; it stays usable."""
    global _enabled
    with _lock:
        recorder, _enabled = _enabled, None
    if recorder is not None:
        recorder.detach()


@contextmanager
def undenia_agent(agent_id: str, agent_name: str | None = None) -> Iterator[None]:
    """Name the agent of every LLM and tool call made inside the block::

        with undenia_agent("contract-review"):
            await agent.run(user_msg=question)

    Sets the LlamaIndex instrument tags ``undenia_agent_id`` (and
    ``undenia_agent_name``), which LlamaIndex passes to every event and span
    of the block, workflow steps included. Other instrument tags are kept.
    """
    if not agent_id:
        raise ValueError("agent_id must not be empty")
    tags: dict[str, Any] = {**active_instrument_tags.get(), TAG_AGENT_ID: agent_id}
    if agent_name:
        tags[TAG_AGENT_NAME] = agent_name
    with instrument_tags(tags):
        yield


def with_mcp_server(tools: Iterable[T], server: str) -> list[T]:
    """Mark LlamaIndex tools as coming from the MCP server ``server``.

    Their ``mcp.call`` / ``mcp.result`` events then carry ``server`` instead
    of ``llamaindex:local``. Sets an ``undenia_mcp_server`` attribute on each
    tool, in place, and returns the tools::

        tools = with_mcp_server(await McpToolSpec(client).to_tool_list_async(), "files")
    """
    if not server:
        raise ValueError("server must not be empty")
    out = []
    for tool in tools:
        setattr(tool, MCP_SERVER_ATTR, server)
        out.append(tool)
    return out
