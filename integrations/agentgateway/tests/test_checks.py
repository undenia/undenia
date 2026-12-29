# SPDX-License-Identifier: Apache-2.0
"""Unit tests of the checks used by the integration tests and the end-to-end script."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import Any

import pytest

import checks

PROMPT = "a prompt"
ARGS = {"invoice_id": "INV-1"}
TOOLS = ("lookup_invoice", "charge_card", "nonexistent", "refund_payment")


def ev(kind: str, agent: str, **data: Any) -> dict[str, Any]:
    return {"kind": kind, "agent": {"id": agent}, "data": data}


def otel_events(version: str = "1.8.1", content: bool = True) -> list[dict[str, Any]]:
    common = {
        "source": "declared",
        "declared_agent_id": "bot",
        "via": {"name": "agentgateway", "version": version},
    }
    prompt_hash = checks.attr_hash(
        "gen_ai.input.messages", checks.compact([{"role": "user", "content": PROMPT}])
    )
    out: list[dict[str, Any]] = []
    for i, (model, tokens, error) in enumerate(
        [("m", 7, None), ("m", 7, None), ("broken-model", 0, "500")]
    ):
        body: dict[str, Any] = {"body_sha256": prompt_hash} if content else {"body_missing": True}
        out.append(ev("llm.request", "tok", trace_id=f"t{i}", **common, **body))
        resp: dict[str, Any] = {
            "operation": "chat",
            "model": model,
            "provider": "openai",
            "tokens_out": tokens,
            "trace_id": f"t{i}",
            **common,
        }
        if error:
            resp["error"] = error
        if not content or error:
            resp["body_missing"] = True
        out.append(ev("llm.response", "tok", **resp))
    for i, tool in enumerate(TOOLS):
        call: dict[str, Any] = {
            "tool": tool,
            "server": "billing",
            "mcp_method": "tools/call",
            "trace_id": f"x{i}",
        }
        if content:
            call["args_sha256"] = checks.attr_hash(
                "gen_ai.tool.call.arguments", checks.compact(ARGS)
            )
            result = {**call}
        else:
            call["args_missing"] = True
            result = {**call, "result_missing": True}
        if tool == "nonexistent" or (content and tool == "charge_card"):
            result["error"] = "tool_failed"
        out.append(ev("mcp.call", "tok", **common, **call))
        out.append(ev("mcp.result", "tok", **common, **result))
    return out


def run_otel(
    events: list[dict[str, Any]], version: str = "1.8.1", content: bool = True
) -> list[str]:
    return checks.check_otel(
        events,
        agw_version=version,
        content=content,
        token_agent="tok",
        declared_agent="bot",
        prompt=PROMPT,
        tool_args=ARGS,
    )


@pytest.mark.parametrize("version", ["1.4.1", "1.5.0", "1.8.1"])
@pytest.mark.parametrize("content", [True, False])
def test_otel_good(version: str, content: bool) -> None:
    assert run_otel(otel_events(version, content), version, content) == []


def _set(kind: str, key: str, value: Any, index: int = 0) -> Callable[[list[dict[str, Any]]], None]:
    def f(events: list[dict[str, Any]]) -> None:
        [e for e in events if e["kind"] == kind][index]["data"][key] = value

    return f


def _drop_kind(kind: str) -> Callable[[list[dict[str, Any]]], None]:
    def f(events: list[dict[str, Any]]) -> None:
        events[:] = [e for e in events if e["kind"] != kind]

    return f


def _agent(events: list[dict[str, Any]]) -> None:
    events[0]["agent"]["id"] = "other"


def _same_trace(events: list[dict[str, Any]]) -> None:
    for e in events:
        e["data"]["trace_id"] = "same"


def _rename_tool(events: list[dict[str, Any]]) -> None:
    for e in events:
        if e["data"].get("tool") == "nonexistent":
            e["data"]["tool"] = "other"


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (_drop_kind("mcp.call"), "unexpected kinds"),
        (_set("mcp.call", "server", "mcp"), "MCP target"),
        (_set("mcp.result", "error", "tool_failed"), "failed tool calls"),
        (_set("llm.request", "source", "observed"), "declared"),
        (_agent, "token's agent"),
        (_set("mcp.call", "declared_agent_id", "x"), "declared_agent_id"),
        (_set("llm.request", "via", {"name": "x", "version": "1"}), "via"),
        (_set("llm.response", "operation", "embeddings"), "operations"),
        (_set("llm.response", "error", None, 2), "failed model call"),
        (_set("llm.response", "tokens_out", 3), "token counts"),
        (_set("llm.response", "provider", "x"), "provider"),
        (_set("llm.request", "body_sha256", "x"), "prompt attribute"),
        (_set("llm.response", "body_missing", True), "answered calls"),
        (_set("mcp.call", "mcp_method", "x"), "mcp_method"),
        (_set("mcp.call", "args_sha256", "x"), "arguments attribute"),
        (_set("mcp.result", "result_missing", True), "result_sha256 missing"),
        (_same_trace, "trace ids"),
        (_rename_tool, "tool names"),
    ],
)
def test_otel_problems(mutate: Callable[[list[dict[str, Any]]], None], message: str) -> None:
    events = otel_events()
    mutate(events)
    problems = run_otel(events)
    assert any(message in p for p in problems), problems


def test_otel_problems_metadata_only() -> None:
    events = otel_events("1.8.1", content=False)
    _set("llm.request", "body_missing", False)(events)
    _set("mcp.call", "args_missing", False)(events)
    problems = run_otel(events, content=False)
    assert any("metadata-only setup recorded a tool hash" in p for p in problems), problems
    assert sum("metadata-only" in p for p in problems) == 2, problems


def chain_events() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for code, stream, tokens in [(200, False, 7), (200, True, 7), (500, False, 0)]:
        out.append(ev("llm.request", "models", body_sha256="b"))
        out.append(
            ev(
                "llm.response",
                "models",
                status=code,
                stream=stream,
                tokens_out=tokens,
                body_sha256="b",
            )
        )
    statuses = {
        "lookup_invoice": "ok",
        "charge_card": "tool_error",
        "nonexistent": "upstream_error",
        "refund_payment": "blocked",
    }
    for tool, status in statuses.items():
        args = checks.sha256_b64(checks.compact(ARGS).encode()) if tool == "lookup_invoice" else "a"
        policy = "deny" if tool == "refund_payment" else "allow"
        out.append(
            ev("mcp.call", "mcp", tool=tool, server="billing", args_sha256=args, policy=policy)
        )
        out.append(
            ev("mcp.result", "mcp", tool=tool, server="billing", status=status, result_sha256="r")
        )
    return out


def run_chain(events: list[dict[str, Any]]) -> list[str]:
    return checks.check_chain(events, mcp_agent="mcp", models_agent="models", tool_args=ARGS)


def test_chain_good() -> None:
    assert run_chain(chain_events()) == []


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (_drop_kind("llm.request"), "unexpected kinds"),
        (_set("mcp.call", "source", "declared"), "observed"),
        (_agent, "attributed"),
        (_set("llm.response", "status", 201), "statuses"),
        (_set("llm.response", "stream", True), "stream"),
        (_set("llm.response", "tokens_out", 1), "token counts"),
        (_set("llm.response", "body_sha256", ""), "body hash"),
        (_set("mcp.result", "status", "ok", 1), "tool statuses"),
        (_set("mcp.call", "policy", "allow", 3), "policy decision"),
        (_set("mcp.call", "server", "x"), "server"),
        (_set("mcp.call", "args_sha256", "x"), "arguments"),
        (_set("mcp.result", "result_sha256", checks.EMPTY_HASH), "result_sha256"),
        (_rename_tool, "tool names"),
    ],
)
def test_chain_problems(mutate: Callable[[list[dict[str, Any]]], None], message: str) -> None:
    events = chain_events()
    mutate(events)
    problems = run_chain(events)
    assert any(message in p for p in problems), problems


def test_version_tuple_and_env_vars() -> None:
    assert checks.version_tuple("v1.8.1") == (1, 8, 1)
    assert checks.version_tuple("1.9.0-alpha.1") == (1, 9, 0)
    assert checks.env_vars("a $A b ${B} $A c$C_1 $1") == ["A", "B", "C_1"]


def test_receiver_parsers(tables_rs: str) -> None:
    keys = checks.receiver_detect_keys(tables_rs)
    assert "gen_ai.tool.name" in keys and "openinference.span.kind" in keys
    assert "gen_ai.input.messages" in checks.receiver_content_attrs(tables_rs)
    with pytest.raises(ValueError, match="not found"):
        checks.receiver_content_attrs(tables_rs, "NOPE")


def test_load_events_and_leaks(tmp_path: Any) -> None:
    raw = (
        b"\n".join(
            json.dumps(x).encode()
            for x in [{"kind": "llm.request", "data": {"a": 1}}, {"checkpoint": 1}, {"kind": "x"}]
        )
        + b"\n\n"
    )
    assert checks.load_events(raw) == [{"kind": "llm.request", "data": {"a": 1}}]
    assert checks.leaks(b"has secret", {"s": "secret", "t": "other", "e": ""}) == ["s"]
    assert checks.calls([{"kind": "llm.x"}, {"kind": "sensor.started"}]) == [{"kind": "llm.x"}]
    p = tmp_path / "x.yaml"
    p.write_text("- 1\n")
    with pytest.raises(TypeError):
        checks.load_yaml(p)


def test_span_helpers() -> None:
    def span(sid: str, parent: str = "", **attrs: Any) -> dict[str, Any]:
        return {"trace_id": "t", "span_id": sid, "parent_span_id": parent, "attributes": attrs}

    spans = [
        span("a", **{"gen_ai.tool.name": "x"}),
        span("b", "a", **{"gen_ai.tool.name": "x", "agentgateway.outbound.kind": "Primary"}),
        span("c", **{"gen_ai.tool.name": "y"}),
        span("d", **{"http.path": "/"}),
    ]
    assert [s["span_id"] for s in checks.recorded_tool_spans(spans)] == ["a", "c"]
    assert [s["span_id"] for s in checks.detected(spans, ["gen_ai.tool.name"])] == ["a", "b", "c"]


def test_otlp_decoder_covers_value_kinds() -> None:
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )
    from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue

    req = ExportTraceServiceRequest()
    rs = req.resource_spans.add()
    s = rs.scope_spans.add().spans.add()
    s.name = "x"
    s.trace_id = bytes(16)
    s.span_id = bytes(8)
    arr = AnyValue()
    arr.array_value.values.add().int_value = 3
    kv = AnyValue()
    kv.kvlist_value.values.add(key="k", value=AnyValue(bool_value=True))
    for key, val in [
        ("arr", arr),
        ("kv", kv),
        ("b", AnyValue(bytes_value=b"\x01")),
        ("none", AnyValue()),
        ("d", AnyValue(double_value=1.5)),
    ]:
        s.attributes.append(KeyValue(key=key, value=val))
    out = checks.otlp_spans(copy.deepcopy(req).SerializeToString())
    assert out[0]["attributes"] == {
        "arr": [3],
        "kv": {"k": True},
        "b": "01",
        "none": None,
        "d": 1.5,
    }
