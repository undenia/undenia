# SPDX-License-Identifier: Apache-2.0
"""Undenia SDK for Python.

* :mod:`undenia.jcs` — RFC 8785 canonical JSON (Undenia integer profile)
* :mod:`undenia.chain` — events, entry hashes, :class:`ChainWriter`
* :mod:`undenia.checkpoint` — Ed25519 signed checkpoints
* :mod:`undenia.verify` — independent verification of JSON Lines exports
* :mod:`undenia.client` — declare LLM, MCP and approval events to the sensor or gateway
* :mod:`undenia.integrations` — ``trace_llm`` and ``trace_tool`` helpers
"""

from __future__ import annotations

from ._version import __version__
from .chain import ChainWriter, entry_hash, entry_hash_b64, validate_event
from .checkpoint import sign_checkpoint, verify_checkpoint_signature
from .client import Client, sanitize_data
from .integrations import trace_llm, trace_tool
from .jcs import canonicalize, parse
from .verify import Report, Status, verify_file, verify_lines

__all__ = [
    "ChainWriter",
    "Client",
    "Report",
    "Status",
    "__version__",
    "canonicalize",
    "entry_hash",
    "entry_hash_b64",
    "parse",
    "sanitize_data",
    "sign_checkpoint",
    "trace_llm",
    "trace_tool",
    "validate_event",
    "verify_checkpoint_signature",
    "verify_file",
    "verify_lines",
]
