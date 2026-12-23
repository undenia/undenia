# SPDX-License-Identifier: Apache-2.0
"""Capture the OTLP requests Langflow's Arize Phoenix tracer really sends, as test fixtures.

Starts the Langflow installed in this environment, headless, with its
Phoenix tracer pointed at a local capture server (one span per request: the
tracer's default simple processor), the OpenAI provider pointed at
``e2e/fake_provider.py`` and the ``records`` MCP server at
``e2e/fake_mcp.py`` (loopback only, no real provider, no real key), and runs
the five cases of ``e2e/cases.py``.

Every request is scrubbed with the scrubber of the receiver's capture harness
(``gateway/tests/otlp/capture/scrub.py``: canaries become ``MARK``, the key,
paths and host name are replaced, resource attributes reduced to
``service.*`` / ``telemetry.*``), checked, and written to
``tests/fixtures/langflow-<release>/NN-<span>.pb`` with ``attributes.json``
(attribute keys and event names per span class, what the weekly canary diffs)
and ``versions.json``.

Usage (from integrations/langflow, Langflow installed in the environment)::

    uv run --no-sync python fixtures/capture.py
    uv run --no-sync python fixtures/capture.py --out /tmp/latest --compare 1.14.1
"""

from __future__ import annotations

import argparse
import difflib
import gzip
import json
import re
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
HARNESS = ROOT.parents[1] / "gateway" / "tests" / "otlp" / "capture"
sys.path.insert(0, str(ROOT / "e2e"))
# After e2e/: the harness has a fake provider of its own.
sys.path.append(str(HARNESS))

import attributes
import scrub
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

import cases
import fake_provider
from harness import free_port
from langflow_server import Langflow

FIXTURES = ROOT / "tests" / "fixtures"
VERSIONS = (
    "langflow",
    "lfx",
    "arize-phoenix-otel",
    "openinference-instrumentation-langchain",
    "langchain-core",
    "langchain-openai",
    "opentelemetry-sdk",
)


class _Capture(BaseHTTPRequestHandler):
    bodies: list[bytes]

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("content-length", "0")))
        if self.headers.get("content-encoding") == "gzip":
            raw = gzip.decompress(raw)
        self.bodies.append(raw)
        self.send_response(200)
        self.send_header("content-type", "application/x-protobuf")
        self.send_header("content-length", "0")
        self.end_headers()


def _label(body: bytes, index: int) -> str:
    req = ExportTraceServiceRequest.FromString(body)
    names = [s.name for rs in req.resource_spans for ss in rs.scope_spans for s in ss.spans]
    first = re.sub(r"[^a-z0-9]+", "-", (names[0] if names else "empty").lower()).strip("-")
    return f"{index:02d}-{first[:40] or 'span'}.pb"


def _mcp(port: int) -> subprocess.Popen[bytes]:
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "e2e" / "fake_mcp.py"), str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    fake_provider.wait_port(port)
    return proc


def capture(out: Path) -> list[Path]:
    otlp_port, provider_port, mcp_port = free_port(), free_port(), free_port()
    handler: type[_Capture] = type("Capture", (_Capture,), {"bodies": []})
    server = ThreadingHTTPServer(("127.0.0.1", otlp_port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    provider = fake_provider.start(provider_port, expected_key=scrub.API_KEY)
    mcp = _mcp(mcp_port)
    env = {
        "PHOENIX_COLLECTOR_ENDPOINT": f"http://127.0.0.1:{otlp_port}",
        "PHOENIX_API_KEY": scrub.API_KEY,
        "OTEL_SERVICE_NAME": "fixture-app",
        "LANGFLOW_SSRF_ALLOWED_HOSTS": "127.0.0.1",
        "LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS": "http://127.0.0.1",
    }
    lf = Langflow(env=env)
    try:
        with lf:
            # Straight to the fake provider and MCP server: the capture is about the spans.
            lf.add_variable("OPENAI_BASE_URL", f"http://127.0.0.1:{provider_port}/v1", "Generic")
            lf.add_variable("OPENAI_API_KEY", scrub.API_KEY)
            lf.add_mcp_server("records", {"url": f"http://127.0.0.1:{mcp_port}/mcp"})
            outcome = cases.run_cases(lf)
        print(json.dumps({"answers": outcome.answers, "errors": sorted(outcome.errors)}))
    finally:
        lf.cleanup()
        server.shutdown()
        provider.shutdown()
        mcp.terminate()
    if not handler.bodies:
        raise SystemExit("no OTLP request received")
    scrubbed = [scrub.scrub(b) for b in handler.bodies]
    for i, body in enumerate(scrubbed):
        if left := scrub.problems(body):
            raise SystemExit(f"request {i} still holds {left}")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    written = []
    for i, body in enumerate(scrubbed):
        path = out / _label(body, i)
        path.write_bytes(body)
        written.append(path)
    (out / "attributes.json").write_text(attributes.dump(attributes.summarize(scrubbed)))
    versions = {name: version(name) for name in VERSIONS}
    (out / "versions.json").write_text(json.dumps(versions, indent=2, sort_keys=True) + "\n")
    return written


def compare(new: Path, committed: str) -> int:
    """Print what changed in the attribute sets against a committed capture; 1 if anything."""
    old_path = FIXTURES / f"langflow-{committed}" / "attributes.json"
    old = old_path.read_text().splitlines(keepends=True)
    new_lines = (new / "attributes.json").read_text().splitlines(keepends=True)
    diff = list(difflib.unified_diff(old, new_lines, str(old_path), str(new), n=2))
    versions = json.loads((new / "versions.json").read_text())
    print(f"## {'changed' if diff else 'unchanged'} ({versions})")
    sys.stdout.writelines(diff)
    return 1 if diff else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("--out", type=Path, help="default: tests/fixtures/langflow-<installed>")
    parser.add_argument("--compare", metavar="RELEASE", help="diff with this committed capture")
    args = parser.parse_args()
    out = args.out or FIXTURES / f"langflow-{version('langflow')}"
    for path in capture(out):
        print(path)
    if args.compare:
        return compare(out, args.compare)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
