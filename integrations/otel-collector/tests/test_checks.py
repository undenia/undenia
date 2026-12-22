# SPDX-License-Identifier: Apache-2.0
"""Unit tests of e2e/checks.py on synthetic inputs."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from undenia.client import content_sha256

import app
import checks

SERVICE = "svc"
TOKEN_AGENT = "tok-agent"


def events(service: str = SERVICE, plan_agent: str = SERVICE) -> list[dict[str, Any]]:
    """The 14 declared events one run of e2e/app.py produces, as the gateway writes them."""

    def ev(kind: str, span: str, **data: Any) -> dict[str, Any]:
        base = {
            "source": "declared",
            "via": {"name": service, "version": "2.3.0"},
            "trace_id": "t1",
            "span_id": span,
            "declared_agent_id": app.AGENT_ID,
        }
        return {"kind": kind, "agent": {"id": TOKEN_AGENT}, "data": {**base, **data}}

    out = []
    for span, op, extra in (
        ("s1", "chat", {"tokens_out": 3}),
        ("s2", "chat", {}),
        ("s3", "chat", {"error": "RateLimitError"}),
        ("s4", "chat", {}),
        ("s5", "embeddings", {}),
    ):
        req = ev("llm.request", span, operation=op)
        if span == "s4":
            req["data"]["declared_agent_id"] = plan_agent
        out += [req, ev("llm.response", span, operation=op, **extra)]
    args = checks.tool_hash("gen_ai.tool.call.arguments", app.TOOL_ARGS)
    out += [
        ev("mcp.call", "t1", tool="lookup_invoice", args_sha256=args, server=f"{service}:local"),
        ev(
            "mcp.result",
            "t1",
            tool="lookup_invoice",
            result_sha256=checks.tool_hash("gen_ai.tool.call.result", app.TOOL_RESULT),
        ),
        ev("mcp.call", "t2", tool="charge_card", args_sha256=args, server=f"{service}:local"),
        ev(
            "mcp.result",
            "t2",
            tool="charge_card",
            error="TimeoutError",
            result_missing=True,
            error_message_sha256=content_sha256(app.TOOL_ERROR.encode()),
        ),
    ]
    return out


def run(evs: list[dict[str, Any]], plan_agent: str = SERVICE) -> list[str]:
    return checks.check_service(
        evs,
        SERVICE,
        token_agent=TOKEN_AGENT,
        declared_agent=app.AGENT_ID,
        plan_agent=plan_agent,
        tool_args=app.TOOL_ARGS,
        tool_result=app.TOOL_RESULT,
        tool_error=app.TOOL_ERROR,
    )


def test_check_service_accepts_a_good_run() -> None:
    assert run(events()) == []
    assert run(events(plan_agent=app.AGENT_ID), plan_agent=app.AGENT_ID) == []


def test_check_service_ignores_other_services_and_observed_events() -> None:
    noise = events(service="other")
    observed = copy.deepcopy(events()[0])
    observed["data"]["source"] = "gateway"
    assert run([*events(), *noise, observed]) == []


def mutate(index: int, **data: Any) -> list[dict[str, Any]]:
    evs = events()
    evs[index]["data"].update(data)
    return evs


@pytest.mark.parametrize(
    ("evs", "fragment"),
    [
        (events()[:-1], "unexpected kinds"),
        (mutate(1, operation="text_completion"), "unexpected operations"),
        (mutate(1, error="x"), "exactly one failed"),
        (mutate(0, declared_agent_id="someone"), "declared agents"),
        (mutate(10, args_sha256="nope"), "args_sha256"),
        (mutate(11, result_sha256="nope"), "result_sha256"),
        (mutate(10, server="elsewhere"), "<service.name>:local"),
        (mutate(13, error=None), "error type"),
        (mutate(13, error_message_sha256="x"), "error message"),
        (mutate(2, trace_id="t2"), "trace id"),
        (mutate(0, via={"name": SERVICE, "version": "9"}), "via.version"),
    ],
)
def test_check_service_reports_each_problem(evs: list[dict[str, Any]], fragment: str) -> None:
    problems = run(evs)
    assert problems
    assert any(fragment in p for p in problems), problems


def test_check_service_reports_wrong_attribution_and_tools() -> None:
    evs = events()
    evs[0]["agent"]["id"] = "intruder"
    assert any("token's agent" in p for p in run(evs))
    evs = events()
    for e in evs[10:]:
        e["data"]["tool"] = "other_" + e["data"]["tool"]
    assert any("tool names" in p for p in run(evs))


def test_check_service_on_the_wrong_plan_agent() -> None:
    assert any("declared agents" in p for p in run(events(), plan_agent=app.AGENT_ID))


def test_load_events_and_declared_from() -> None:
    lines = [json.dumps(e) for e in events()]
    lines += ["", json.dumps({"checkpoint": 1}), json.dumps({"kind": "x", "data": "no"})]
    loaded = checks.load_events("\n".join(lines).encode())
    assert len(loaded) == 14
    assert len(checks.declared_from(loaded, SERVICE)) == 14
    assert checks.declared_from(loaded, "nobody") == []


def test_leaks() -> None:
    raw = b'{"a": "PROMPT-1", "b": "x"}'
    assert checks.leaks(raw, {"prompt": "PROMPT-1", "answer": "ANSWER-2", "empty": ""}) == [
        "prompt"
    ]


def test_parse_condition() -> None:
    assert checks.parse_condition(
        'span.attributes["a"] == nil and span.attributes["b"] != nil'
    ) == [[("a", True), ("b", False)]]
    assert checks.parse_condition('span.attributes["a"] != nil or span.attributes["b"] != nil') == [
        [("a", False)],
        [("b", False)],
    ]
    with pytest.raises(ValueError, match="mixed"):
        checks.parse_condition(
            'span.attributes["a"] == nil and span.attributes["b"] == nil or '
            'span.attributes["c"] == nil'
        )
    with pytest.raises(ValueError, match="unsupported"):
        checks.parse_condition('IsMatch(span.name, "chat.*")')


def test_condition_evaluation() -> None:
    cond = 'span.attributes["a"] != nil or span.attributes["b"] != nil'
    assert checks.condition_true(cond, {"b": 1})
    assert not checks.condition_true(cond, {"c": 1})
    assert checks.condition_keys([cond, 'span.attributes["a"] == nil']) == ["a", "b"]


def test_filter_and_tail_config_errors() -> None:
    with pytest.raises(ValueError, match="list of strings"):
        checks.filter_conditions({"processors": {"filter/undenia": {"trace_conditions": "x"}}})
    bad = {"processors": {"tail_sampling/undenia": {"policies": [{"type": "probabilistic"}]}}}
    with pytest.raises(ValueError, match="ottl_condition"):
        checks.tail_policy_conditions(bad)


def test_load_yaml_refuses_a_list(tmp_path: Path) -> None:
    path = tmp_path / "x.yaml"
    path.write_text("- a\n- b\n")
    with pytest.raises(TypeError):
        checks.load_yaml(path)


def test_receiver_detect_keys_on_a_snippet() -> None:
    src = """
fn gen_ai_detect(a: &Attrs<'_>) -> bool {
    ["x.one", "x.two"].iter().any(|k| a.has(k))
}

fn other(a: &Attrs<'_>) -> bool {
    a.has("not.this")
}

fn vercel_detect(a: &Attrs<'_>) -> bool {
    a.has("x.three") || a.has("x.one")
}
"""
    assert checks.receiver_detect_keys(src) == ["x.one", "x.two", "x.three"]


def test_otlp_json_spans() -> None:
    doc = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [{"key": "service.name", "value": {"stringValue": "a"}}]
                },
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "name": "chat",
                                "traceId": "ab",
                                "attributes": [{"key": "k", "value": {"intValue": "1"}}],
                            },
                            {"name": "other"},
                        ]
                    }
                ],
            },
            {"scopeSpans": [{"spans": [{"name": "no-resource"}]}]},
        ]
    }
    spans = checks.otlp_json_spans([json.dumps(doc), "  "])
    assert [(s["name"], s["service"]) for s in spans] == [
        ("chat", "a"),
        ("other", "a"),
        ("no-resource", None),
    ]
    assert spans[0]["attributes"] == {"k": {"intValue": "1"}}


def test_complete_lines() -> None:
    assert checks.complete_lines('{"a": 1}\n{"b"') == ['{"a": 1}']
    assert checks.complete_lines("x\ny\n") == ["x", "y"]
    assert checks.complete_lines("") == []


def test_otlp_spans_any_values() -> None:
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )
    from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue

    req = ExportTraceServiceRequest()
    span = req.resource_spans.add().scope_spans.add().spans.add()
    span.name = "x"
    values = {
        "s": AnyValue(string_value="v"),
        "i": AnyValue(int_value=3),
        "b": AnyValue(bytes_value=b"\x01\x02"),
        "none": AnyValue(),
    }
    arr = AnyValue()
    arr.array_value.values.add().string_value = "a"
    values["arr"] = arr
    kv = AnyValue()
    kv.kvlist_value.values.append(KeyValue(key="k", value=AnyValue(bool_value=True)))
    values["kv"] = kv
    for key, value in values.items():
        span.attributes.append(KeyValue(key=key, value=value))
    out = checks.otlp_spans(req.SerializeToString())[0]["attributes"]
    assert out == {"s": "v", "i": 3, "b": "0102", "none": None, "arr": ["a"], "kv": {"k": True}}


def forwarded() -> list[dict[str, Any]]:
    def span(name: str, sid: str, parent: str, **attrs: Any) -> dict[str, Any]:
        return {
            "name": name,
            "span_id": sid,
            "parent_span_id": parent,
            "attributes": attrs,
            "events": [],
            "status": {"code": 0, "message": ""},
            "resource": {"service.name": SERVICE, "service.version": "1"},
            "scope": {"name": "scope"},
            "scope_schema_url": "https://opentelemetry.io/schemas/1.37.0",
            "resource_schema_url": "",
        }

    spans = [span("invoke_agent", "a", "root", **{"gen_ai.operation.name": "invoke_agent"})]
    spans += [span("chat", f"c{i}", "a", **{"gen_ai.operation.name": "chat"}) for i in range(5)]
    spans.append(span("chat", "p", "plan", **{"gen_ai.operation.name": "chat"}))
    spans.append(span("execute_tool", "t", "a", **{"gen_ai.tool.name": "x"}))
    spans[-1]["status"] = {"code": 2, "message": "boom"}
    return spans


def fwd(spans: list[dict[str, Any]], **kw: Any) -> list[str]:
    return checks.check_forwarded(
        spans, SERVICE, "1", detect_keys=["gen_ai.operation.name", "gen_ai.tool.name"], **kw
    )


def test_check_forwarded() -> None:
    assert fwd(forwarded()) == []
    spans = forwarded()
    spans[1]["attributes"] = {"http.route": "/x", "note": "DB-MARK"}
    spans[1]["name"] = "GET /x"
    spans[2]["resource"] = {"service.name": "other"}
    spans[3]["scope"] = {"name": ""}
    problems = fwd(spans, dropped_names=["GET /x"], dropped_marks=["DB-MARK"])
    for fragment in (
        "without a GenAI attribute",
        "should have been dropped",
        "DB-MARK",
        "service.name",
        "service.version lost",
        "scope lost",
    ):
        assert any(fragment in p for p in problems), (fragment, problems)


def test_check_forwarded_structure_problems() -> None:
    spans = forwarded()[:-1]
    for s in spans:
        s["scope_schema_url"] = ""
    problems = fwd(spans)
    for fragment in ("7 spans forwarded", "schema URL", "error status"):
        assert any(fragment in p for p in problems), (fragment, problems)
    spans = [s for s in forwarded() if s["name"] != "invoke_agent"]
    problems = fwd(spans)
    assert any("0 agent spans" in p for p in problems)
    assert any("parent that was not forwarded" in p for p in problems)
    spans = forwarded()
    spans[1]["parent_span_id"] = "elsewhere"
    assert any("linked to the agent span" in p for p in fwd(spans))
