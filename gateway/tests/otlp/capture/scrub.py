# SPDX-License-Identifier: Apache-2.0
"""Scrub captured OTLP requests and prove that no content is left in them.

Captures run against the fake provider (``fake_provider.py``) and apps whose
prompts, instructions and tool results are all canaries
(``CANARY-<WORD>-<digits>``). Scrubbing, on the decoded protobuf:

- every canary in any string (attribute values at any depth, JSON strings
  inside attribute values, event attributes, span names, status messages,
  link attributes) becomes ``MARK``, so the fixture keeps the shape of the
  content (the receiver still finds and hashes it) without the content;
- the fake API key, the user's home and working directories and the host
  name become placeholders wherever they appear;
- resource attributes are reduced to ``service.*`` and ``telemetry.*``
  (host, process, OS and container attributes are dropped).

``check`` re-reads written fixtures and fails if a canary, the key, a path
or the host name is still there, or if a resource attribute outside the
allow list remains. ``python scrub.py check <dir>...`` runs it from the CLI.
"""

from __future__ import annotations

import os
import re
import socket
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue

CANARY_RE = re.compile(r"CANARY-[A-Z]+-[0-9]+")
API_KEY = "fixture-key"
RESOURCE_PREFIXES = ("service.", "telemetry.")
RESOURCE_DROPPED_EXACT = ("service.instance.id",)


def _secrets() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = [(API_KEY, "scrubbed-key")]
    for path in {str(Path.home()), os.getcwd(), str(Path(__file__).resolve().parents[4])}:
        if len(path) > 1:
            found.append((path, "/scrubbed"))
    host = socket.gethostname()
    if len(host) >= 4:
        found.append((host, "scrubbed-host"))
    # Longest first, so a working directory under the home is replaced whole.
    return sorted(found, key=lambda p: -len(p[0]))


def scrub_text(text: str) -> str:
    text = CANARY_RE.sub("MARK", text)
    for secret, placeholder in _secrets():
        text = text.replace(secret, placeholder)
    return text


def _scrub_value(v: AnyValue) -> None:
    which = v.WhichOneof("value")
    if which == "string_value":
        v.string_value = scrub_text(v.string_value)
    elif which == "bytes_value":
        raw = v.bytes_value.decode("utf-8", "replace")
        if scrub_text(raw) != raw:
            v.bytes_value = scrub_text(raw).encode()
    elif which == "array_value":
        for item in v.array_value.values:
            _scrub_value(item)
    elif which == "kvlist_value":
        _scrub_attrs(v.kvlist_value.values)


def _scrub_attrs(attrs: Any) -> None:
    for kv in attrs:
        kv.key = scrub_text(kv.key)
        _scrub_value(kv.value)


def scrub(body: bytes) -> bytes:
    """Return the scrubbed form of an ``ExportTraceServiceRequest`` body."""
    req = ExportTraceServiceRequest.FromString(body)
    for rs in req.resource_spans:
        kept = [
            KeyValue(key=kv.key, value=kv.value)
            for kv in rs.resource.attributes
            if kv.key.startswith(RESOURCE_PREFIXES) and kv.key not in RESOURCE_DROPPED_EXACT
        ]
        del rs.resource.attributes[:]
        rs.resource.attributes.extend(kept)
        _scrub_attrs(rs.resource.attributes)
        for ss in rs.scope_spans:
            _scrub_attrs(ss.scope.attributes)
            for span in ss.spans:
                span.name = scrub_text(span.name)
                span.status.message = scrub_text(span.status.message)
                span.trace_state = ""
                _scrub_attrs(span.attributes)
                for ev in span.events:
                    ev.name = scrub_text(ev.name)
                    _scrub_attrs(ev.attributes)
                for link in span.links:
                    link.trace_state = ""
                    _scrub_attrs(link.attributes)
    return req.SerializeToString(deterministic=True)


def _keep_resource(resource: Any) -> None:
    kept = [
        KeyValue(key=kv.key, value=kv.value)
        for kv in resource.attributes
        if kv.key.startswith(RESOURCE_PREFIXES) and kv.key not in RESOURCE_DROPPED_EXACT
    ]
    del resource.attributes[:]
    resource.attributes.extend(kept)
    _scrub_attrs(resource.attributes)


def scrub_logs(body: bytes) -> bytes:
    """Return the scrubbed form of an ``ExportLogsServiceRequest`` body."""
    req = ExportLogsServiceRequest.FromString(body)
    for rl in req.resource_logs:
        _keep_resource(rl.resource)
        for sl in rl.scope_logs:
            _scrub_attrs(sl.scope.attributes)
            for r in sl.log_records:
                if r.HasField("body"):
                    _scrub_value(r.body)
                _scrub_attrs(r.attributes)
                r.event_name = scrub_text(r.event_name)
    return req.SerializeToString(deterministic=True)


def logs_problems(body: bytes) -> list[str]:
    """Like :func:`problems`, for a logs request."""
    found: list[str] = []
    req = ExportLogsServiceRequest.FromString(body)
    strings: list[str] = []
    for rl in req.resource_logs:
        for kv in rl.resource.attributes:
            if not kv.key.startswith(RESOURCE_PREFIXES) or kv.key in RESOURCE_DROPPED_EXACT:
                found.append(f"resource attribute {kv.key}")
        for sl in rl.scope_logs:
            for r in sl.log_records:
                strings.append(r.event_name)
                strings.extend(_strings(r.body))
                for kv in r.attributes:
                    strings.append(kv.key)
                    strings.extend(_strings(kv.value))
    for s in strings:
        if CANARY_RE.search(s):
            found.append(f"canary in {s[:40]!r}...")
    for secret, _ in _secrets():
        if secret.encode() in body:
            found.append("key, path or host name left in the raw bytes")
    if CANARY_RE.search(body.decode("latin-1")):
        found.append("canary left in the raw bytes")
    return sorted(set(found))


def _strings(v: AnyValue) -> Iterator[str]:
    which = v.WhichOneof("value")
    if which == "string_value":
        yield v.string_value
    elif which == "bytes_value":
        yield v.bytes_value.decode("utf-8", "replace")
    elif which == "array_value":
        for item in v.array_value.values:
            yield from _strings(item)
    elif which == "kvlist_value":
        for kv in v.kvlist_value.values:
            yield kv.key
            yield from _strings(kv.value)


def all_strings(req: ExportTraceServiceRequest) -> Iterator[str]:
    for rs in req.resource_spans:
        for kv in rs.resource.attributes:
            yield kv.key
            yield from _strings(kv.value)
        for ss in rs.scope_spans:
            yield ss.scope.name
            yield ss.scope.version
            for span in ss.spans:
                yield span.name
                yield span.status.message
                for kv in span.attributes:
                    yield kv.key
                    yield from _strings(kv.value)
                for ev in span.events:
                    yield ev.name
                    for kv in ev.attributes:
                        yield kv.key
                        yield from _strings(kv.value)
                for link in span.links:
                    for kv in link.attributes:
                        yield from _strings(kv.value)


def problems(body: bytes) -> list[str]:
    """What is still in a fixture that must not be (empty list: clean)."""
    found: list[str] = []
    req = ExportTraceServiceRequest.FromString(body)
    for rs in req.resource_spans:
        for kv in rs.resource.attributes:
            if not kv.key.startswith(RESOURCE_PREFIXES) or kv.key in RESOURCE_DROPPED_EXACT:
                found.append(f"resource attribute {kv.key}")
    for s in all_strings(req):
        if CANARY_RE.search(s):
            found.append(f"canary in {s[:40]!r}...")
        for secret, _ in _secrets():
            if secret in s:
                found.append("key, path or host name left in a string")
    for secret, _ in _secrets():
        if secret.encode() in body:
            found.append("key, path or host name left in the raw bytes")
    if CANARY_RE.search(body.decode("latin-1")):
        found.append("canary left in the raw bytes")
    return sorted(set(found))


def check(dirs: list[Path]) -> int:
    bad = 0
    for d in dirs:
        files = sorted(d.glob("*.pb"))
        if not files:
            print(f"{d}: no fixture", file=sys.stderr)
            bad += 1
        for f in files:
            check_one = logs_problems if f.name.startswith("logs-") else problems
            for p in check_one(f.read_bytes()):
                print(f"{f}: {p}", file=sys.stderr)
                bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    if len(sys.argv) < 3 or sys.argv[1] != "check":
        raise SystemExit("usage: scrub.py check <fixture dir>...")
    raise SystemExit(check([Path(a) for a in sys.argv[2:]]))
