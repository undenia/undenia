# SPDX-License-Identifier: Apache-2.0
"""Fixture hygiene, with the scrubber of the receiver's capture harness.

``gateway/tests/otlp/capture/scrub.py`` is the one that scrubbed the
captures (``fixtures/capture.py``); its ``problems`` reports any canary, key,
path or host name left, and any resource attribute outside ``service.*`` /
``telemetry.*``. On top of it: no gateway token, provider key or ``Bearer``.
"""

from __future__ import annotations

import sys
from pathlib import Path

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

sys.path.append(str(Path(__file__).resolve().parents[3] / "gateway" / "tests" / "otlp" / "capture"))

import scrub


def problems(capture: Path) -> list[str]:
    found = []
    for path in sorted(capture.glob("*.pb")):
        raw = path.read_bytes()
        found += [f"{path.name}: {p}" for p in scrub.problems(raw)]
        for needle in (b"Bearer", b"provider-key", b"/home/", b"/root/", b"/tmp/"):
            if needle in raw:
                found.append(f"{path.name}: {needle.decode()}")
    return found


def scopes(path: Path) -> set[str]:
    req = ExportTraceServiceRequest.FromString(path.read_bytes())
    return {ss.scope.name for rs in req.resource_spans for ss in rs.scope_spans}
