# SPDX-License-Identifier: Apache-2.0
"""Checks shared by the tests and the end-to-end script of the agentgateway setup.

Pure functions only (no process, no network): reading the configuration
files and the receiver's mapping tables, decoding the OTLP requests
agentgateway sends, and the assertions made on an exported Undenia journal.
"""

from __future__ import annotations

import base64
import hashlib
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
TABLES_RS = ROOT.parent.parent / "gateway" / "src" / "otlp" / "tables.rs"

# The content attributes config/undenia-tracing-content.yaml adds.
CONTENT_ATTRIBUTES = (
    "gen_ai.input.messages",
    "gen_ai.output.messages",
    "gen_ai.tool.call.arguments",
    "gen_ai.tool.call.result",
)
# agentgateway releases from which the outbound MCP span also carries
# `gen_ai.tool.name`: the receiver then records that child span, which has
# none of the content attributes, instead of the request span (see the design).
CHILD_TOOL_SPAN_SINCE = (1, 5)
# agentgateway releases that set an error status (and `error.type`) on the span
# of a model call the provider failed (5xx). Before, the receiver records the
# call as answered.
ERROR_STATUS_SINCE = (1, 6)

_ENV = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)")


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict):
        raise TypeError(f"{path}: not a mapping")
    return data


def version_tuple(version: str) -> tuple[int, ...]:
    """``"1.8.1"`` or ``"v1.8.1"`` as ``(1, 8, 1)`` (pre-release suffixes ignored)."""
    core = version.strip().lstrip("v").split("-")[0]
    return tuple(int(p) for p in core.split("."))


def env_vars(text: str) -> list[str]:
    """Variables agentgateway expands in a configuration file, in order."""
    out: list[str] = []
    for name in _ENV.findall(text):
        if name not in out:
            out.append(name)
    return out


# --- the receiver's tables (gateway/src/otlp/tables.rs) ---------------------------


def receiver_detect_keys(tables_rs: str) -> list[str]:
    """Attribute names the receiver's `*_detect` functions look for, in order."""
    keys: list[str] = []
    for body in re.findall(r"fn \w+_detect\([^)]*\)[^{]*\{(.*?)\n\}", tables_rs, re.S):
        for key in re.findall(r'"([^"]+)"', body):
            if key not in keys:
                keys.append(key)
    return keys


def receiver_content_attrs(tables_rs: str, table: str = "GEN_AI") -> list[str]:
    """Exact content attribute names of one table (request, response, args, result)."""
    m = re.search(rf"pub const {table}: Table = Table \{{(.*?)\n\}};", tables_rs, re.S)
    if m is None:
        raise ValueError(f"table {table} not found")
    return re.findall(r'Pattern::Exact\("([^"]+)"\)', m.group(1))


# --- OTLP requests sent by agentgateway ---------------------------------------------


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
                        "attributes": {kv.key: _any_value(kv.value) for kv in s.attributes},
                        "status": {"code": int(s.status.code), "message": s.status.message},
                        "resource": resource,
                        "scope": {"name": ss.scope.name, "version": ss.scope.version},
                    }
                )
    return out


def detected(spans: Iterable[Mapping[str, Any]], keys: Iterable[str]) -> list[dict[str, Any]]:
    """Spans the receiver reads (they carry one of its detection attributes)."""
    ks = list(keys)
    return [dict(s) for s in spans if any(k in s["attributes"] for k in ks)]


def tool_spans(spans: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [dict(s) for s in spans if "gen_ai.tool.name" in s["attributes"]]


def recorded_tool_spans(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tool spans the receiver records: a tool span with a tool child is a wrapper."""
    tools = tool_spans(spans)
    parents = {(s["trace_id"], s["parent_span_id"]) for s in tools}
    return [s for s in tools if (s["trace_id"], s["span_id"]) not in parents]


# --- exported Undenia journal ------------------------------------------------------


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


def calls(events: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in events if e["kind"].startswith(("llm.", "mcp."))]


def leaks(raw: bytes, values: Mapping[str, str]) -> list[str]:
    """Labels of the values found in clear in ``raw``."""
    return [label for label, value in values.items() if value and value.encode() in raw]


def attr_hash(name: str, value: str) -> str:
    """The receiver's documented hash of one content attribute."""
    return content_sha256({"attributes": {name: value}, "events": []})


def compact(doc: Any) -> str:
    """JSON as agentgateway's CEL ``toJson`` writes it (no spaces)."""
    return json.dumps(doc, separators=(",", ":"))


def sha256_b64(data: bytes) -> str:
    """The gateway's hash form: unpadded base64url SHA-256."""
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


EMPTY_HASH = sha256_b64(b"")


def _by_tool(evs: Iterable[dict[str, Any]], kind: str) -> dict[str, dict[str, Any]]:
    return {str(e["data"].get("tool")): e["data"] for e in evs if e["kind"] == kind}


def check_otel(
    events: list[dict[str, Any]],
    *,
    agw_version: str,
    content: bool,
    token_agent: str,
    declared_agent: str,
    prompt: str,
    tool_args: Mapping[str, Any],
) -> list[str]:
    """Problems with the declared events of one ``otel`` run (empty: all good)."""
    problems: list[str] = []
    mine = calls(events)
    kinds = Counter(e["kind"] for e in mine)
    want = Counter({"llm.request": 3, "llm.response": 3, "mcp.call": 4, "mcp.result": 4})
    if kinds != want:
        return [f"unexpected kinds {dict(kinds)} (A2A, initialize and tools/list record nothing)"]
    if any(e["data"].get("source") != "declared" for e in mine):
        problems.append("not recorded as declared events")
    if any(e["agent"]["id"] != token_agent for e in mine):
        problems.append("not attributed to the token's agent")
    if any(e["data"].get("declared_agent_id") != declared_agent for e in mine):
        problems.append("declared_agent_id is not the agent agentgateway authenticated")
    via = {(e["data"]["via"].get("name"), e["data"]["via"].get("version")) for e in mine}
    if via != {("agentgateway", agw_version)}:
        problems.append(f"via is {via}, expected agentgateway {agw_version}")
    responses = [e["data"] for e in mine if e["kind"] == "llm.response"]
    requests = [e["data"] for e in mine if e["kind"] == "llm.request"]
    if {r.get("operation") for r in responses} != {"chat"}:
        problems.append("unexpected operations")
    failed = [r for r in responses if r.get("error")]
    if version_tuple(agw_version) >= ERROR_STATUS_SINCE:
        if (
            len(failed) != 1
            or failed[0].get("error") != "500"
            or failed[0].get("model") != ("broken-model")
        ):
            problems.append(f"expected one failed model call (error 500), got {failed}")
    elif failed:
        problems.append(f"agentgateway {agw_version} does not flag failed calls, got {failed}")
    if sorted(r.get("tokens_out", 0) for r in responses) != [0, 7, 7]:
        problems.append("token counts of the streamed and plain calls lost")
    if any(r.get("provider") != "openai" for r in responses):
        problems.append("provider is not openai")
    prompt_hash = attr_hash("gen_ai.input.messages", compact([{"role": "user", "content": prompt}]))
    if content:
        if any(r.get("body_sha256") != prompt_hash for r in requests):
            problems.append("llm.request body_sha256 is not the hash of the prompt attribute")
        if sum(1 for r in responses if not r.get("body_missing")) != 2:
            problems.append("llm.response body_sha256 missing on the answered calls")
    elif not all(r.get("body_missing") for r in requests + responses):
        problems.append("metadata-only setup recorded a body hash")
    tool_calls = _by_tool(mine, "mcp.call")
    tool_results = _by_tool(mine, "mcp.result")
    if set(tool_calls) != {"lookup_invoice", "charge_card", "nonexistent", "refund_payment"}:
        return [*problems, f"tool names {sorted(tool_calls)}"]
    if any(d.get("mcp_method") != "tools/call" for d in tool_calls.values()):
        problems.append("mcp_method is not tools/call")
    hashed = content and version_tuple(agw_version) < CHILD_TOOL_SPAN_SINCE
    lookup_call, lookup_result = tool_calls["lookup_invoice"], tool_results["lookup_invoice"]
    if hashed:
        want_args = attr_hash("gen_ai.tool.call.arguments", compact(dict(tool_args)))
        if lookup_call.get("args_sha256") != want_args:
            problems.append("args_sha256 is not the hash of the arguments attribute")
        if lookup_result.get("result_missing"):
            problems.append("result_sha256 missing")
    elif not (lookup_call.get("args_missing") and lookup_result.get("result_missing")):
        problems.append(
            "tool content hashes found where the receiver records agentgateway's outbound span"
        )
    if len({e["data"].get("trace_id") for e in mine}) != 7:
        problems.append("trace ids not kept (one trace per request)")
    return problems


def check_chain(
    events: list[dict[str, Any]],
    *,
    mcp_agent: str,
    models_agent: str,
    tool_args: Mapping[str, Any],
) -> list[str]:
    """Problems with the observed events of one ``chain`` run (empty: all good)."""
    problems: list[str] = []
    mine = calls(events)
    kinds = Counter(e["kind"] for e in mine)
    want = Counter({"llm.request": 3, "llm.response": 3, "mcp.call": 4, "mcp.result": 4})
    if kinds != want:
        return [f"unexpected kinds {dict(kinds)}"]
    if any(e["data"].get("source") == "declared" for e in mine):
        problems.append("chain events must be observed by the gateway, not declared")
    for e in mine:
        want_agent = mcp_agent if e["kind"].startswith("mcp.") else models_agent
        if e["agent"]["id"] != want_agent:
            problems.append(f"{e['kind']} attributed to {e['agent']['id']}, not {want_agent}")
            break
    responses = [e["data"] for e in mine if e["kind"] == "llm.response"]
    if sorted(r.get("status", 0) for r in responses) != [200, 200, 500]:
        problems.append("model call statuses lost")
    if sorted(bool(r.get("stream")) for r in responses) != [False, False, True]:
        problems.append("streamed call not recorded as a stream")
    if sorted(r.get("tokens_out", 0) for r in responses) != [0, 7, 7]:
        problems.append("token counts lost")
    if any(not r.get("body_sha256") for r in responses):
        problems.append("model call without body hash")
    tool_calls = _by_tool(mine, "mcp.call")
    tool_results = _by_tool(mine, "mcp.result")
    if set(tool_results) != {"lookup_invoice", "charge_card", "nonexistent", "refund_payment"}:
        return [*problems, f"tool names {sorted(tool_results)}"]
    statuses = {t: d.get("status") for t, d in tool_results.items()}
    want_status = {
        "lookup_invoice": "ok",
        "charge_card": "tool_error",
        "nonexistent": "upstream_error",
        "refund_payment": "blocked",
    }
    if statuses != want_status:
        problems.append(f"tool statuses {statuses}")
    if tool_calls["refund_payment"].get("policy") != "deny":
        problems.append("the gateway's policy decision is not recorded")
    if any(d.get("server") != "billing" for d in tool_calls.values()):
        problems.append("server is not the gateway's MCP server name")
    if tool_calls["lookup_invoice"].get("args_sha256") != sha256_b64(
        compact(dict(tool_args)).encode()
    ):
        problems.append("args_sha256 is not the hash of the arguments")
    if tool_results["lookup_invoice"].get("result_sha256") in (None, "", EMPTY_HASH):
        problems.append("result_sha256 missing")
    return problems
