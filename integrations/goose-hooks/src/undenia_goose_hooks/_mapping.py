# SPDX-License-Identifier: Apache-2.0
"""Pure functions that turn a Goose hook payload into declared events.

Nothing here runs Goose or touches the network, so the mapping can be tested on
recorded payloads. See ``design/0010-goose-connector.md`` ("Built-in tools
through hooks") for the rules.

Goose sends one JSON object on the hook's stdin (``HookContext`` in
``crates/goose/src/hooks/mod.rs``). The members used here:

=====================  ===========  ==============================================
member                 since Goose  use
=====================  ===========  ==============================================
``event``              1.34         ``PreToolUse``, ``PostToolUse``,
                                    ``PostToolUseFailure``
``session_id``         1.34         copied
``tool_name``          1.34         copied as ``tool``; ``<ext>__`` prefix gives
                                    ``extension``
``tool_input``         1.34         SHA-256 only (``args_sha256``)
``working_dir``        1.34         SHA-256 only (``working_dir_sha256``)
``tool_call_id``       1.48         copied as ``call_id``
``tool_output``        1.64         SHA-256 only (``result_sha256``);
                                    ``structuredContent.exit_code`` copied
``error``              1.64         SHA-256 only (``error_sha256``)
=====================  ===========  ==============================================
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from undenia.client import content_sha256
from undenia.encoding import sha256_b64url

__all__ = [
    "LOCAL_SERVER",
    "MODES",
    "DeclaredEvent",
    "Mode",
    "build_events",
    "call_id",
    "hash_value",
    "is_skipped",
    "tool_extension",
]

# Built-in tools are not MCP calls (SPEC §6 has no tool.* kind yet).
LOCAL_SERVER = "goose:local"
PRE = "PreToolUse"
POST = "PostToolUse"
FAILURE = "PostToolUseFailure"
TOOL_EVENTS = frozenset({PRE, POST, FAILURE})
EXT_DELIM = "__"

Mode = Literal["post", "pre-and-post"]
MODES: tuple[Mode, ...] = ("post", "pre-and-post")

MAX_LABEL_BYTES = 256
MAX_ID_BYTES = 256
MAX_VERSION_BYTES = 64
EMPTY = b""


@dataclass(frozen=True)
class DeclaredEvent:
    """One event to declare: a SPEC §6 kind and its ``data`` (before sanitizing)."""

    kind: str
    data: dict[str, Any]


def _cut(value: str, limit: int) -> str:
    raw = value.encode("utf-8")
    if len(raw) <= limit:
        return value
    return raw[:limit].decode("utf-8", errors="ignore")


def _label(value: object, limit: int = MAX_LABEL_BYTES) -> str | None:
    if isinstance(value, str) and value.strip():
        return _cut(value.strip(), limit)
    return None


def hash_value(value: object) -> tuple[str, bool]:
    """``(sha256, fallback)`` of a JSON value from the payload.

    Strings are hashed as UTF-8, anything else as its RFC 8785 form, like the
    SDK's ``content_sha256``. A value the SDK cannot canonicalize (nested more
    than 32 levels) is hashed as sorted, compact JSON instead and ``fallback``
    is True, so the event can say which method was used.
    """
    if value is None:
        return content_sha256(EMPTY), False
    try:
        return content_sha256(value), False
    except (TypeError, ValueError, RecursionError):
        raw = json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
        ).encode("utf-8", errors="surrogatepass")
        return sha256_b64url(raw), True


def tool_extension(tool_name: str) -> str | None:
    """The extension key of a Goose tool name (``todo__todo_write`` -> ``todo``).

    Tools of the ``developer`` platform extension (``shell``, ``write``,
    ``edit``, ``tree``) and a few others carry no prefix: None.
    """
    ext, sep, tool = tool_name.partition(EXT_DELIM)
    return ext if sep and ext and tool else None


def is_skipped(tool_name: str, skip_extensions: Collection[str]) -> bool:
    """True for tools of an extension already recorded by the gateway."""
    ext = tool_extension(tool_name)
    return ext is not None and ext in skip_extensions


def call_id(payload: Mapping[str, Any], args_sha: str, unique: str | None) -> tuple[str, bool]:
    """``(call_id, derived)``.

    Goose 1.48 and newer send ``tool_call_id`` (the model's call id). Older
    versions do not: the id is derived from the session, the tool and the
    arguments, plus ``unique`` when the call and the result are declared by
    the same hook run.
    """
    given = _label(payload.get("tool_call_id"), MAX_ID_BYTES)
    if given:
        return given, False
    session = _label(payload.get("session_id")) or "goose"
    tool = _label(payload.get("tool_name")) or "unknown"
    parts = [session, tool, args_sha[:16]]
    if unique:
        parts.append(unique)
    return _cut(":".join(parts), MAX_ID_BYTES), True


def _via(goose_version: str | None) -> dict[str, Any]:
    # Not `source`: the sensor and the gateway reserve that member.
    via: dict[str, Any] = {"name": "goose"}
    version = _label(goose_version, MAX_VERSION_BYTES)
    if version:
        via["version"] = version
    return via


def _exit_code(output: object) -> int | None:
    if not isinstance(output, Mapping):
        return None
    structured = output.get("structuredContent")
    if not isinstance(structured, Mapping):
        return None
    code = structured.get("exit_code")
    if isinstance(code, int) and not isinstance(code, bool) and -(2**31) <= code < 2**31:
        return code
    return None


def build_events(
    payload: Mapping[str, Any],
    *,
    mode: Mode = "post",
    goose_version: str | None = None,
    skip_extensions: Collection[str] = (),
    unique: str | None = None,
) -> list[DeclaredEvent]:
    """The events to declare for one hook payload (possibly none).

    * ``post`` mode: ``PostToolUse`` / ``PostToolUseFailure`` give ``mcp.call``
      and ``mcp.result`` together; ``PreToolUse`` gives nothing.
    * ``pre-and-post`` mode: ``PreToolUse`` gives ``mcp.call`` (marked
      ``declared_before_call``), the post events give ``mcp.result`` only.

    Any other event, a payload without a tool name, and the tools of an
    extension in ``skip_extensions`` give nothing.
    """
    event = payload.get("event")
    if not isinstance(event, str) or event not in TOOL_EVENTS:
        return []
    tool_name = _label(payload.get("tool_name"))
    if tool_name is None or is_skipped(tool_name, skip_extensions):
        return []
    if event == PRE and mode != "pre-and-post":
        return []

    raw_args = payload.get("tool_input")
    args_sha, args_fallback = hash_value(raw_args if raw_args is not None else {})
    the_id, derived = call_id(payload, args_sha, unique if mode == "post" else None)
    base: dict[str, Any] = {
        "server": LOCAL_SERVER,
        "tool": tool_name,
        "call_id": the_id,
    }
    if derived:
        base["call_id_derived"] = True
    ext = tool_extension(tool_name)
    if ext:
        base["extension"] = ext
    session = _label(payload.get("session_id"), MAX_ID_BYTES)
    if session:
        base["session_id"] = session
    working_dir = payload.get("working_dir")
    if isinstance(working_dir, str) and working_dir:
        base["working_dir_sha256"] = content_sha256(working_dir)
    base["goose_event"] = event
    base["via"] = _via(goose_version)
    base["args_sha256"] = args_sha
    if args_fallback:
        base["args_hash"] = "json-sorted"

    call = DeclaredEvent("mcp.call", dict(base))
    if event == PRE:
        call.data["declared_before_call"] = True
        return [call]

    result = DeclaredEvent("mcp.result", dict(base))
    output = payload.get("tool_output")
    if output is None:
        # Goose before 1.64 does not pass the result to hooks.
        result.data["result_missing"] = True
    result_sha, result_fallback = hash_value(output)
    result.data["result_sha256"] = result_sha
    if result_fallback:
        result.data["result_hash"] = "json-sorted"
    code = _exit_code(output)
    if code is not None:
        result.data["exit_code"] = code
    if event == POST:
        result.data["status"] = "ok"
    else:
        result.data["status"] = "error"
        # The tool reported an error, or the call failed or was denied before
        # producing a result. Goose's error text can quote the arguments or the
        # output: only its hash is kept.
        # `tool_error`: the tool answered with isError; `call_failed`: no result
        # (transport error, or denied by the approval policy); `failed`: Goose
        # before 1.64, which says nothing more.
        error_text = payload.get("error")
        if isinstance(output, Mapping):
            result.data["error"] = "tool_error"
        elif isinstance(error_text, str):
            result.data["error"] = "call_failed"
        else:
            result.data["error"] = "failed"
        if isinstance(error_text, str):
            result.data["error_sha256"] = content_sha256(error_text)
    if mode == "post":
        return [call, result]
    return [result]
