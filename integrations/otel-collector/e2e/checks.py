# SPDX-License-Identifier: Apache-2.0
"""Checks shared by the tests and the end-to-end script of the Collector setup.

Pure functions only (no process, no network): reading the configuration
files, the attribute list the gateway's OTLP receiver detects, a small
evaluator for the OTTL conditions the configuration uses, decoding the OTLP
requests the Collector forwards, and the assertions made on an exported
Undenia journal.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import yaml
from undenia.client import content_sha256

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CONFIG = ROOT / "config"
TABLES_RS = ROOT.parent.parent / "gateway" / "src" / "otlp" / "tables.rs"

# `span.attributes["name"] == nil` or `!= nil`, the only OTTL form used here.
_COND = re.compile(r'^span\.attributes\["([^"\\]+)"\]\s*(==|!=)\s*nil$')


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict):
        raise TypeError(f"{path}: not a mapping")
    return data


def receiver_detect_keys(tables_rs: str) -> list[str]:
    """Attribute names the receiver's `*_detect` functions look for, in order."""
    keys: list[str] = []
    for body in re.findall(r"fn \w+_detect\([^)]*\)[^{]*\{(.*?)\n\}", tables_rs, re.S):
        for key in re.findall(r'"([^"]+)"', body):
            if key not in keys:
                keys.append(key)
    return keys


def parse_condition(text: str) -> list[list[tuple[str, bool]]]:
    """Parse ``a == nil and b == nil`` (or ``or``) into a list of conjunctions.

    Each conjunction is a list of ``(attribute, is_nil)``; the condition is
    true when any conjunction is true. Raises ``ValueError`` on anything else.
    """
    text = " ".join(text.split())
    if " and " in text and " or " in text:
        raise ValueError(f"mixed and/or not supported: {text}")
    parts = text.split(" or ") if " or " in text else [text]
    groups: list[list[tuple[str, bool]]] = []
    for part in parts:
        terms: list[tuple[str, bool]] = []
        for term in part.split(" and "):
            m = _COND.match(term.strip())
            if not m:
                raise ValueError(f"unsupported OTTL condition: {term!r}")
            terms.append((m.group(1), m.group(2) == "=="))
        groups.append(terms)
    return groups


def condition_true(text: str, attrs: Mapping[str, Any]) -> bool:
    return any(
        all((name not in attrs) == is_nil for name, is_nil in group)
        for group in parse_condition(text)
    )


def filter_conditions(cfg: Mapping[str, Any], name: str = "filter/undenia") -> list[str]:
    conds = cfg["processors"][name]["trace_conditions"]
    if not isinstance(conds, list) or not all(isinstance(c, str) for c in conds):
        raise ValueError("trace_conditions must be a list of strings")
    return conds


def filter_drops(conditions: Iterable[str], attrs: Mapping[str, Any]) -> bool:
    """True when the filter processor drops a span with these attributes."""
    return any(condition_true(c, attrs) for c in conditions)


def condition_keys(conditions: Iterable[str]) -> list[str]:
    keys: list[str] = []
    for cond in conditions:
        for group in parse_condition(cond):
            for name, _ in group:
                if name not in keys:
                    keys.append(name)
    return keys


def tail_policy_conditions(
    cfg: Mapping[str, Any], name: str = "tail_sampling/undenia"
) -> list[str]:
    policies = cfg["processors"][name]["policies"]
    if len(policies) != 1 or policies[0]["type"] != "ottl_condition":
        raise ValueError("expected exactly one ottl_condition policy")
    conds = policies[0]["ottl_condition"]["span"]
    return [str(c) for c in conds]


def tail_keeps(conditions: Iterable[str], trace_spans: Iterable[Mapping[str, Any]]) -> bool:
    """True when the tail sampling policy keeps a trace with these span attributes."""
    conds = list(conditions)
    return any(condition_true(c, attrs) for attrs in trace_spans for c in conds)


# --- OTLP requests forwarded by the Collector --------------------------------


def _any_value(v: Any) -> Any:
    kind = v.WhichOneof("value")
    if kind is None:
        return None
    if kind == "array_value":
        return [_any_value(x) for x in v.array_value.values]
    if kind == "kvlist_value":
        return {kv.key: _any_value(kv.value) for kv in v.kvlist_value.values}
    if kind == "bytes_value":
        return v.bytes_value.hex()
    return getattr(v, kind)


def otlp_spans(body: bytes) -> list[dict[str, Any]]:
    """Decode one OTLP/HTTP protobuf trace request into flat span records."""
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    req = ExportTraceServiceRequest.FromString(body)
    out: list[dict[str, Any]] = []
    for rs in req.resource_spans:
        resource = {kv.key: _any_value(kv.value) for kv in rs.resource.attributes}
        for ss in rs.scope_spans:
            for s in ss.spans:
                out.append(
                    {
                        "name": s.name,
                        "trace_id": s.trace_id.hex(),
                        "span_id": s.span_id.hex(),
                        "parent_span_id": s.parent_span_id.hex(),
                        "kind": int(s.kind),
                        "start": int(s.start_time_unix_nano),
                        "end": int(s.end_time_unix_nano),
                        "attributes": {kv.key: _any_value(kv.value) for kv in s.attributes},
                        "events": [
                            {
                                "name": e.name,
                                "attributes": {kv.key: _any_value(kv.value) for kv in e.attributes},
                            }
                            for e in s.events
                        ],
                        "status": {"code": int(s.status.code), "message": s.status.message},
                        "resource": resource,
                        "resource_schema_url": rs.schema_url,
                        "scope": {"name": ss.scope.name, "version": ss.scope.version},
                        "scope_schema_url": ss.schema_url,
                    }
                )
    return out


def complete_lines(text: str) -> list[str]:
    """Lines of a file another process is still writing (the last partial line dropped)."""
    lines = text.split("\n")
    return lines[:-1]


def otlp_json_spans(lines: Iterable[str]) -> list[dict[str, Any]]:
    """Flat span records (name, trace id, attributes) from OTLP JSON lines.

    This is the format of the Collector's file exporter, used in the tests as
    the team's existing tracing backend.
    """
    out: list[dict[str, Any]] = []
    for line in lines:
        if not line.strip():
            continue
        doc = json.loads(line)
        for rs in doc.get("resourceSpans", []):
            res = {a["key"]: a.get("value") for a in rs.get("resource", {}).get("attributes", [])}
            for ss in rs.get("scopeSpans", []):
                for s in ss.get("spans", []):
                    out.append(
                        {
                            "name": s.get("name", ""),
                            "trace_id": s.get("traceId", ""),
                            "service": (res.get("service.name") or {}).get("stringValue"),
                            "attributes": {
                                a["key"]: a.get("value") for a in s.get("attributes", [])
                            },
                        }
                    )
    return out


# --- Exported Undenia journal --------------------------------------------------


def load_events(raw: bytes) -> list[dict[str, Any]]:
    """Events of a JSONL export (checkpoints and other records skipped)."""
    events = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        doc = json.loads(line)
        if isinstance(doc, dict) and "kind" in doc and isinstance(doc.get("data"), dict):
            events.append(doc)
    return events


def declared_from(events: Iterable[dict[str, Any]], service: str) -> list[dict[str, Any]]:
    return [
        e
        for e in events
        if e["data"].get("source") == "declared"
        and (e["data"].get("via") or {}).get("name") == service
    ]


def leaks(raw: bytes, values: Mapping[str, str]) -> list[str]:
    """Labels of the values found in clear in ``raw``."""
    return [label for label, value in values.items() if value and value.encode() in raw]


def tool_hash(name: str, value: str) -> str:
    """The receiver's documented hash of one content attribute."""
    return content_sha256({"attributes": {name: value}, "events": []})


def check_service(
    events: list[dict[str, Any]],
    service: str,
    *,
    token_agent: str,
    declared_agent: str,
    plan_agent: str,
    tool_args: str,
    tool_result: str,
    tool_error: str,
    service_version: str = "2.3.0",
) -> list[str]:
    """Problems with the declared events of one run of e2e/app.py (empty: all good).

    ``plan_agent`` is the agent expected on the model call made below the
    ``plan`` span: the agent id when whole traces reach the gateway, the
    service name when the span filter dropped ``plan``.
    """
    problems: list[str] = []
    mine = declared_from(events, service)
    kinds = Counter(e["kind"] for e in mine)
    if kinds != Counter({"llm.request": 5, "llm.response": 5, "mcp.call": 2, "mcp.result": 2}):
        problems.append(f"{service}: unexpected kinds {dict(kinds)}")
        return problems
    if any(e["agent"]["id"] != token_agent for e in mine):
        problems.append(f"{service}: not attributed to the token's agent")
    if any(e["data"]["via"].get("version") != service_version for e in mine):
        problems.append(f"{service}: via.version is not service.version")
    responses = [e for e in mine if e["kind"] == "llm.response"]
    if sorted(e["data"].get("operation", "") for e in responses) != [
        "chat",
        "chat",
        "chat",
        "chat",
        "embeddings",
    ]:
        problems.append(f"{service}: unexpected operations")
    if len([e for e in responses if e["data"].get("error")]) != 1:
        problems.append(f"{service}: expected exactly one failed model call")
    # Six calls sit right below the agent span; the seventh sits below `plan`.
    expected = Counter({declared_agent: 6})
    expected[plan_agent] += 1
    found = Counter(
        e["data"].get("declared_agent_id") for e in mine if e["kind"] in ("llm.request", "mcp.call")
    )
    if found != expected:
        problems.append(f"{service}: declared agents {dict(found)}")
    calls = {e["data"].get("tool"): e["data"] for e in mine if e["kind"] == "mcp.call"}
    results = {e["data"].get("tool"): e["data"] for e in mine if e["kind"] == "mcp.result"}
    if set(calls) != {"lookup_invoice", "charge_card"}:
        problems.append(f"{service}: tool names {sorted(map(str, calls))}")
        return problems
    if calls["lookup_invoice"].get("args_sha256") != tool_hash(
        "gen_ai.tool.call.arguments", tool_args
    ):
        problems.append(f"{service}: args_sha256 is not the documented hash")
    if results["lookup_invoice"].get("result_sha256") != tool_hash(
        "gen_ai.tool.call.result", tool_result
    ):
        problems.append(f"{service}: result_sha256 is not the documented hash")
    if calls["lookup_invoice"].get("server") != f"{service}:local":
        problems.append(f"{service}: tool server is not <service.name>:local")
    charge = results["charge_card"]
    if charge.get("error") != "TimeoutError" or charge.get("result_missing") is not True:
        problems.append(f"{service}: failed tool call without its error type")
    if charge.get("error_message_sha256") != content_sha256(tool_error.encode()):
        problems.append(f"{service}: error message not reduced to its hash")
    if len({e["data"].get("trace_id") for e in mine}) != 1:
        problems.append(f"{service}: trace id not kept")
    return problems


def check_forwarded(
    spans: list[dict[str, Any]],
    service: str,
    service_version: str,
    *,
    detect_keys: Iterable[str],
    dropped_names: Iterable[str] = (),
    dropped_marks: Iterable[str] = (),
    expected: int = 8,
) -> list[str]:
    """Problems with the spans the Collector forwarded for one run (empty: all good).

    Checks the filter (only spans with a detected attribute, none of the
    dropped span names or marks) and that the Collector preserved what the
    receiver reads: resource attributes, scope name, version and schema URL,
    span events, status, and parent links.
    """
    problems: list[str] = []
    keys = list(detect_keys)
    if len(spans) != expected:
        problems.append(f"{len(spans)} spans forwarded, expected {expected}")
    for s in spans:
        if s["resource"].get("service.name") != service:
            problems.append(f"{s['name']}: service.name {s['resource'].get('service.name')!r}")
        if s["resource"].get("service.version") != service_version:
            problems.append(f"{s['name']}: service.version lost")
        if not any(k in s["attributes"] for k in keys):
            problems.append(f"{s['name']}: forwarded without a GenAI attribute")
        if not s["scope"]["name"]:
            problems.append(f"{s['name']}: instrumentation scope lost")
    names = {s["name"] for s in spans}
    for name in dropped_names:
        if name in names:
            problems.append(f"{name}: should have been dropped")
    blob = json.dumps(spans)
    for mark in dropped_marks:
        if mark in blob:
            problems.append(f"{mark}: found in the forwarded spans")
    if not any(s["scope_schema_url"] or s["resource_schema_url"] for s in spans):
        problems.append("no schema URL forwarded (semconv version lost)")
    failed = [s for s in spans if s["status"]["code"] == 2]
    if not failed or not all(s["status"]["message"] or s["events"] for s in failed):
        problems.append("error status or exception events lost")
    by_id = {s["span_id"]: s for s in spans}
    roots = [s for s in spans if s["parent_span_id"] not in by_id]
    agents = [s for s in spans if s["attributes"].get("gen_ai.operation.name") == "invoke_agent"]
    if len(agents) != 1:
        problems.append(f"{len(agents)} agent spans forwarded, expected 1")
    else:
        below = [s for s in spans if s["parent_span_id"] == agents[0]["span_id"]]
        if len(below) != expected - 2:
            problems.append(f"{len(below)} spans linked to the agent span")
    # The agent span and the call made below the dropped `plan` span have
    # parents that were not forwarded.
    if len(roots) != 2:
        problems.append(f"{len(roots)} spans with a parent that was not forwarded, expected 2")
    return problems
