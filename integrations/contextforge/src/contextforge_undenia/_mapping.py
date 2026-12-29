# SPDX-License-Identifier: Apache-2.0
"""Pure functions that turn ContextForge hook payloads into declared events.

They read ContextForge objects by attribute name only (duck typing), so they
work across releases and can be tested on recorded payloads. See
``design/0030-contextforge-connector.md`` for the rules.
"""

from __future__ import annotations

import math
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from undenia.client import content_sha256

__all__ = [
    "LOCAL_SERVER",
    "CallContext",
    "DeclaredEvent",
    "ToolIdentity",
    "content_hash",
    "context_of",
    "tool_call_event",
    "tool_identity",
    "tool_result_event",
]

LOCAL_SERVER = "contextforge:local"
MAX_LABEL_BYTES = 256
INTEGRATION_TYPES = frozenset({"MCP", "REST", "A2A", "GRPC"})
EMPTY = b""


@dataclass(frozen=True)
class DeclaredEvent:
    """One event to declare: a SPEC §6 kind and its ``data`` (before sanitizing)."""

    kind: str
    data: dict[str, Any]


@dataclass(frozen=True)
class CallContext:
    """Who called, and through which virtual server and team."""

    request_id: str | None = None
    user: str | None = None
    tenant_id: str | None = None
    server_id: str | None = None


@dataclass(frozen=True)
class ToolIdentity:
    """Server, tool name on that server, name in the gateway, and integration type."""

    server: str
    tool: str
    gateway_tool: str
    tool_type: str
    server_name: str | None = None


def cut(value: str, limit: int = MAX_LABEL_BYTES) -> str:
    raw = value.encode("utf-8", errors="replace")
    if len(raw) <= limit:
        return raw.decode("utf-8")
    return raw[:limit].decode("utf-8", errors="ignore")


def _str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def get_member(obj: object, name: str) -> Any:
    """``obj[name]`` for mappings, else ``getattr(obj, name, None)``; never raises."""
    if isinstance(obj, Mapping):
        return obj.get(name)
    try:
        return getattr(obj, name, None)
    except Exception:  # a property that raises is treated as absent
        return None


def to_jsonable(value: object, *, _depth: int = 0) -> Any:
    """JSON form of content, used only to hash it. ``None`` members are left out."""
    if _depth > 48:
        return "<nested too deeply>"
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return content_sha256(bytes(value))
    if isinstance(value, Mapping):
        return {
            str(k): to_jsonable(v, _depth=_depth + 1) for k, v in value.items() if v is not None
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_jsonable(v, _depth=_depth + 1) for v in value]
    dump = getattr(value, "model_dump", None)
    dumped: object = None
    if callable(dump):
        try:
            dumped = dump(mode="json", by_alias=True, exclude_none=True)
        except Exception:  # an odd object is hashed by its str below
            dumped = None
    if dumped is not None:
        return to_jsonable(dumped, _depth=_depth + 1)
    return str(value)


def content_hash(value: object) -> str:
    """SHA-256 of content: a string as its UTF-8 bytes, anything else as JCS of its JSON form.

    ``None`` (no content) hashes as empty bytes.
    """
    if value is None:
        return content_sha256(EMPTY)
    if isinstance(value, str):
        return content_sha256(value)
    return content_sha256(to_jsonable(value))


def context_of(context: object) -> CallContext:
    """Read a ``PluginContext`` into a ``CallContext``."""
    gctx = get_member(context, "global_context")
    user = get_member(gctx, "user")
    if not isinstance(user, str):
        # An e-mail address in some releases, a mapping with the profile in others.
        user = get_member(user, "email") or get_member(user, "sub")
    server_id = _str(get_member(gctx, "server_id"))
    return CallContext(
        request_id=_str(get_member(gctx, "request_id")),
        user=_str(user),
        tenant_id=_str(get_member(gctx, "tenant_id")),
        server_id=None if server_id == "unknown" else server_id,
    )


def api_host(url: object) -> str | None:
    """Host (and port) of a URL, never its path, query or credentials."""
    if not isinstance(url, str):
        # ContextForge hands Pydantic URL objects to the hooks, not strings.
        url = str(url) if get_member(url, "host") is not None else None
    text = _str(url)
    if text is None:
        return None
    try:
        parsed = urllib.parse.urlsplit(text if "//" in text else f"//{text}")
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return None
    if not host:
        return None
    return f"{host}:{port}" if port else host


def tool_identity(name: object, context: object) -> ToolIdentity:
    """Name a tool as its own server knows it, from the metadata ContextForge attaches.

    Tools of a federated MCP server get ``mcp:<host[:port]>`` of that server, as in
    the other connectors; REST, gRPC and A2A tools get ``contextforge:local``.
    """
    metadata = get_member(get_member(context, "global_context"), "metadata")
    tool = get_member(metadata, "tool")
    gateway = get_member(metadata, "gateway")
    gateway_tool = _str(name) or "unknown"
    raw_type = _str(get_member(tool, "integration_type"))
    kind = raw_type.upper() if raw_type else "UNKNOWN"
    server = LOCAL_SERVER
    if kind == "MCP":
        host = api_host(get_member(gateway, "url")) or api_host(get_member(tool, "url"))
        server = f"mcp:{host}" if host else "mcp:unknown"
    slug = _str(get_member(gateway, "slug"))
    return ToolIdentity(
        server=cut(server),
        tool=cut(_str(get_member(tool, "original_name")) or gateway_tool),
        gateway_tool=cut(gateway_tool),
        tool_type=kind.lower() if kind in INTEGRATION_TYPES else "unknown",
        server_name=cut(slug) if slug else None,
    )


def common_fields(
    cc: CallContext, identity: ToolIdentity, host_version: str | None
) -> dict[str, Any]:
    """Members shared by both events: where the call happened, never what it said."""
    out: dict[str, Any] = {
        "server": identity.server,
        "tool": identity.tool,
        "gateway_tool": identity.gateway_tool,
        "tool_type": identity.tool_type,
    }
    if identity.server_name:
        out["server_name"] = identity.server_name
    # The user is an e-mail address and the correlation id can be chosen by the
    # client (X-Correlation-ID): only their hashes leave.
    if cc.user:
        out["user_sha256"] = content_sha256(cc.user)
    if cc.request_id:
        out["request_sha256"] = content_sha256(cc.request_id)
    if cc.tenant_id:
        out["team_id"] = cut(cc.tenant_id)
    if cc.server_id:
        out["server_id"] = cut(cc.server_id)
    # Not `source`: the sensor and the gateway reserve that member.
    via: dict[str, Any] = {"name": "contextforge"}
    if host_version:
        via["version"] = cut(host_version, 64)
    out["via"] = via
    return out


def tool_call_event(
    cc: CallContext,
    identity: ToolIdentity,
    args: object,
    *,
    call_id: str,
    host_version: str | None = None,
) -> DeclaredEvent:
    """``mcp.call`` for a ``tool_pre_invoke`` hook."""
    return DeclaredEvent(
        "mcp.call",
        {
            **common_fields(cc, identity, host_version),
            "call_id": call_id,
            "args_sha256": content_hash({} if args is None else args),
        },
    )


def _status_code(result: object) -> int | None:
    structured = get_member(result, "structuredContent") or get_member(result, "structured_content")
    code = get_member(structured, "status_code")
    if isinstance(code, int) and not isinstance(code, bool) and 100 <= code <= 599:
        return code
    return None


def tool_result_event(
    cc: CallContext,
    identity: ToolIdentity,
    *,
    call_id: str,
    args_sha256: str | None,
    result: object,
    status: str | None = None,
    duration_ms: int | None = None,
    host_version: str | None = None,
) -> DeclaredEvent:
    """``mcp.result`` for a ``tool_post_invoke`` hook.

    ``status`` is read from the result (``isError``) when it is left out.
    """
    failed = get_member(result, "isError") is True or get_member(result, "is_error") is True
    data: dict[str, Any] = {
        **common_fields(cc, identity, host_version),
        "call_id": call_id,
        "result_sha256": content_hash(result),
        "status": status or ("error" if failed else "ok"),
    }
    if args_sha256 is not None:
        data["args_sha256"] = args_sha256
    if failed:
        data["error"] = "tool_error"
        code = _status_code(result)
        if code is not None:
            data["error_code"] = code
    if duration_ms is not None:
        data["duration_ms"] = max(0, int(duration_ms))
    return DeclaredEvent("mcp.result", data)
