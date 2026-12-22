# SPDX-License-Identifier: Apache-2.0
"""Undenia connector for Goose's built-in tools.

A Goose plugin whose ``PostToolUse`` / ``PostToolUseFailure`` hooks (and
optionally ``PreToolUse``) declare ``mcp.call`` / ``mcp.result`` events with
server ``goose:local`` for the tools that run inside Goose (developer shell,
file edits, platform extensions). Only SHA-256 hashes of arguments, results
and errors leave the process. See ``design/0010-goose-connector.md``.
"""

from __future__ import annotations

from ._config import HookConfig, load_config, parse_config
from ._hook import HookOutcome, run_hook
from ._mapping import LOCAL_SERVER, DeclaredEvent, build_events
from ._version import __version__

__all__ = [
    "LOCAL_SERVER",
    "DeclaredEvent",
    "HookConfig",
    "HookOutcome",
    "__version__",
    "build_events",
    "load_config",
    "parse_config",
    "run_hook",
]
