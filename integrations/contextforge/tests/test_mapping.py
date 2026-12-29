# SPDX-License-Identifier: Apache-2.0
"""The mapping, on payloads recorded from real ContextForge releases."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cpex.framework.memory import CopyOnWriteDict
from pydantic import AnyHttpUrl
from undenia.client import content_sha256

from contextforge_undenia import (
    LOCAL_SERVER,
    CallContext,
    ToolIdentity,
    content_hash,
    context_of,
    tool_call_event,
    tool_identity,
    tool_result_event,
)
from contextforge_undenia._mapping import api_host, cut, to_jsonable

from .conftest import FIXTURES, recorded_context

IDENTITY = ToolIdentity("mcp:h", "t", "g-t", "mcp")


def ctx(**members: Any) -> SimpleNamespace:
    return SimpleNamespace(global_context=SimpleNamespace(**members))


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_recorded_calls(path: Path) -> None:
    pre, post, _, failed = json.loads(path.read_text())
    context = recorded_context(pre)
    identity = tool_identity(pre["payload"]["name"], context)
    assert identity == ToolIdentity(
        server="mcp:localhost:8000",
        tool="payroll_lookup",
        gateway_tool="payroll-payroll-lookup",
        tool_type="mcp",
        server_name="payroll",
    )
    cc = context_of(context)
    assert cc.user == "erin.example@corp.test"
    call = tool_call_event(cc, identity, pre["payload"]["args"], call_id="c", host_version="1")
    assert call.kind == "mcp.call"
    assert call.data["args_sha256"] == content_sha256({"query": "ARG-MARK-7781"})
    assert call.data["user_sha256"] == content_sha256("erin.example@corp.test")
    assert call.data["via"] == {"name": "contextforge", "version": "1"}
    ok = tool_result_event(
        cc, identity, call_id="c", args_sha256="a", result=post["payload"]["result"], duration_ms=-1
    )
    assert (ok.data["status"], ok.data["duration_ms"]) == ("ok", 0)
    assert "error" not in ok.data
    # Members that ContextForge leaves empty do not change the hash.
    text = post["payload"]["result"]["content"][0]["text"]
    assert ok.data["result_sha256"] == content_sha256(
        {"content": [{"type": "text", "text": text}], "isError": False}
    )
    bad = tool_result_event(
        cc, identity, call_id="c", args_sha256=None, result=failed["payload"]["result"]
    )
    assert (bad.data["status"], bad.data["error"]) == ("error", "tool_error")
    everything = json.dumps([call.data, ok.data, bad.data])
    assert "MARK" not in everything
    assert "erin" not in everything


def test_identity_of_other_tools() -> None:
    def of(tool: Any, gateway: Any = None) -> ToolIdentity:
        return tool_identity("gw-tool", ctx(metadata={"tool": tool, "gateway": gateway}))

    rest = of({"integration_type": "REST", "original_name": "tool", "url": "https://x.test/k"})
    assert (rest.server, rest.tool, rest.tool_type) == (LOCAL_SERVER, "tool", "rest")
    assert of({"integration_type": "MCP"}).server == "mcp:unknown"
    assert of({"integration_type": "MCP", "url": "https://u:p@x.test/s?k=1"}).server == "mcp:x.test"
    assert of({"integration_type": "secret words"}).tool_type == "unknown"
    bare = tool_identity(None, ctx())
    assert (bare.server, bare.tool, bare.tool_type) == (LOCAL_SERVER, "unknown", "unknown")


def test_context_variants() -> None:
    assert context_of(None) == CallContext()
    assert context_of(ctx(user={"sub": "s"}, server_id="unknown")) == CallContext(user="s")
    full = context_of(ctx(user="u", request_id="r", tenant_id="t", server_id="v"))
    data = tool_call_event(full, IDENTITY, None, call_id="c").data
    assert (data["team_id"], data["server_id"]) == ("t", "v")
    assert data["request_sha256"] == content_sha256("r")
    assert data["args_sha256"] == content_sha256({})


def test_http_status_of_a_failed_call() -> None:
    def code(value: object) -> object:
        result = {"isError": True, "structuredContent": {"status_code": value}}
        event = tool_result_event(
            CallContext(), IDENTITY, call_id="c", args_sha256=None, result=result
        )
        return event.data.get("error_code")

    assert code(503) == 503
    assert code(True) is None
    assert code("503 for erin") is None
    assert code(7) is None


def test_hashing() -> None:
    class Odd:
        def model_dump(self, **_: Any) -> Any:
            raise RuntimeError

        def __str__(self) -> str:
            return "odd"

    class Model:
        def model_dump(self, **_: Any) -> Any:
            return {"a": 1}

    # cpex hands copy-on-write dicts to the hooks: json.dumps sees them as empty.
    lazy = CopyOnWriteDict({"a": 1})
    assert content_hash(lazy) == content_sha256({"a": 1}) != content_sha256({})
    assert content_hash(None) == content_sha256(b"")
    assert content_hash("x") == content_sha256("x")
    assert to_jsonable([Model(), Odd(), (1.5,), float("nan")]) == [{"a": 1}, "odd", [1.5], "nan"]
    assert to_jsonable(b"x") == content_sha256(b"x")
    deep: Any = "x"
    for _ in range(60):
        deep = [deep]
    assert "nested too deeply" in str(to_jsonable(deep))


def test_labels() -> None:
    assert cut("é" * 200) == "é" * 128
    assert cut("a\ud800") == "a?"
    assert api_host("x.test:81/path") == "x.test:81"
    assert api_host(AnyHttpUrl("http://u:p@localhost:81/path?k=1")) == "localhost:81"
    assert api_host(object()) is None
    assert api_host("http://[bad") is None
    assert api_host("http://") is None

    class Raises:
        @property
        def global_context(self) -> Any:
            raise RuntimeError

    assert context_of(Raises()) == CallContext()
