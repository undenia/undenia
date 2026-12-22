# SPDX-License-Identifier: Apache-2.0
"""Undenia connector for OpenHands.

Declares what OpenHands agents do to the local Undenia sensor or to the
Undenia gateway: every action (commands, file edits, browsing, MCP tools...)
as ``mcp.call``, every observation as ``mcp.result`` (``server`` =
``openhands:runtime``), and every model call as ``llm.request`` /
``llm.response`` through ``undenia-litellm``. Only hashes of prompts,
responses, arguments and outputs leave the process.

::

    import openhands_undenia

    openhands_undenia.instrument()   # then use OpenHands as usual

* :func:`instrument` / :func:`instrument_from_env` / :func:`uninstrument`
* :class:`Recorder` — the conversation callback (``recorder.for_conversation``)
* :func:`build_events` — the mapping, usable without OpenHands
"""

from __future__ import annotations

from ._instrument import instrument, instrument_from_env, instrumented, uninstrument
from ._mapping import SERVER, DeclaredEvent, PendingCall, build_events
from ._recorder import ConversationCallback, Recorder, RecorderStats
from ._version import __version__

__all__ = [
    "SERVER",
    "ConversationCallback",
    "DeclaredEvent",
    "PendingCall",
    "Recorder",
    "RecorderStats",
    "__version__",
    "build_events",
    "instrument",
    "instrument_from_env",
    "instrumented",
    "uninstrument",
]
