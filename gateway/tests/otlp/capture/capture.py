# SPDX-License-Identifier: Apache-2.0
"""Capture the OTLP requests an agent framework really sends, as fixtures.

For one framework of ``frameworks.py``: start a local OTLP/HTTP capture
server and the fake model provider, run the framework's app (installed in a
throw-away environment with ``uv run --with``) with its OTLP trace exporter
pointed at the capture server, then scrub every request body
(``scrub.py``), check that no content is left, and write:

- ``<out>/NN-<span names>.pb``: the scrubbed ``ExportTraceServiceRequest``
  bodies, in the order received (replayed by ``gateway/tests/otlp.rs``);
- ``<out>/attributes.json``: the attribute sets of the spans
  (``attributes.py``), diffed by the weekly canary;
- ``<out>/versions.json``: the versions the capture ran with;
- ``<out-root>-logs/<framework>/logs-NN.pb``: the scrubbed
  ``ExportLogsServiceRequest`` bodies, for apps that export logs.

No network beyond the package index, no real model provider, no real key.

Usage (from this directory)::

    uv run --locked python capture.py langgraph            # pinned versions
    uv run --locked python capture.py --all                # every agent framework
    uv run --locked python capture.py --all --latest --out-root /tmp/canary
    uv run --locked python capture.py --group openllmetry  # OpenLLMetry instrumentations
"""

from __future__ import annotations

import argparse
import difflib
import gzip
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

import attributes
import fake_provider
import scrub
from frameworks import FRAMEWORKS, Framework

DEFAULT_ROOT = HERE.parent.parent / "fixtures" / "otlp"
PYTHON = os.environ.get("CAPTURE_PYTHON", "3.13")
UUID_RE = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"


class _Capture(BaseHTTPRequestHandler):
    bodies: list[bytes]
    logs: list[bytes]
    other: list[str]

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        if self.headers.get("transfer-encoding", "").lower() == "chunked":
            raw = b""
            while size := int(self.rfile.readline().strip() or b"0", 16):
                raw += self.rfile.read(size)
                self.rfile.readline()
            self.rfile.readline()
        else:
            raw = self.rfile.read(int(self.headers.get("content-length", "0")))
        if self.headers.get("content-encoding") == "gzip":
            raw = gzip.decompress(raw)
        protobuf = "json" not in (self.headers.get("content-type") or "")
        if self.path.rstrip("/").endswith("/v1/traces") and protobuf:
            self.bodies.append(raw)
        elif self.path.rstrip("/").endswith("/v1/logs") and protobuf:
            self.logs.append(raw)
        else:
            self.other.append(f"{self.path} {self.headers.get('content-type')}")
        self.send_response(200)
        self.send_header("content-type", "application/x-protobuf")
        self.send_header("content-length", "0")
        self.end_headers()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _label(body: bytes, index: int) -> str:
    req = ExportTraceServiceRequest.FromString(body)
    names = [s.name for rs in req.resource_spans for ss in rs.scope_spans for s in ss.spans]
    root = re.sub(UUID_RE, "", names[-1] if names else "empty")
    first = re.sub(r"[^a-z0-9]+", "-", root.lower()).strip("-")
    return f"{index:02d}-{len(names)}-spans-{first[:40] or 'span'}.pb"


def _python(fw: Framework, latest: bool) -> list[str]:
    """The interpreter command for the framework's app."""
    if fw.local:
        # Locked in this project (the OpenTelemetry end-to-end workflow
        # already runs the latest OpenTelemetry releases).
        return [sys.executable]
    cmd = ["uv", "run", "--no-project", "--isolated", "--python", PYTHON]
    for spec in fw.latest if latest else fw.pinned:
        cmd += ["--with", spec]
    if latest:
        cmd += ["--refresh"]
    return [*cmd, "python"]


def capture(fw: Framework, out: Path, latest: bool) -> list[Path]:
    otlp_port, provider_port = _free_port(), _free_port()
    handler: type[_Capture] = type("Capture", (_Capture,), {"bodies": [], "logs": [], "other": []})
    server = ThreadingHTTPServer(("127.0.0.1", otlp_port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    provider = fake_provider.start(provider_port)
    base = f"http://127.0.0.1:{provider_port}/v1"
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "OPENAI_"))},
        "OPENAI_BASE_URL": base,
        "OPENAI_API_BASE": base,
        "OPENAI_API_KEY": scrub.API_KEY,
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://127.0.0.1:{otlp_port}/v1/traces",
        "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://127.0.0.1:{otlp_port}",
        "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
        "OTEL_TRACES_EXPORTER": "otlp",
        "OTEL_LOGS_EXPORTER": "otlp" if fw.logs else "none",
        "OTEL_METRICS_EXPORTER": "none",
        # One batch at shutdown, so the capture does not depend on timing.
        "OTEL_BSP_SCHEDULE_DELAY": "600000",
        "OTEL_BLRP_SCHEDULE_DELAY": "600000",
        "OTEL_BSP_MAX_EXPORT_BATCH_SIZE": "512",
        "PYTHONUNBUFFERED": "1",
        **fw.env,
    }
    cmd = [*_python(fw, latest), str(HERE / fw.app)]
    try:
        subprocess.run(cmd, env=env, check=True, timeout=900, cwd=HERE)
        versions = subprocess.run(
            [*_python(fw, latest), str(HERE / "apps" / "_versions.py"), *fw.versions_of],
            env=env,
            check=True,
            timeout=300,
            cwd=HERE,
            capture_output=True,
            text=True,
        ).stdout
    finally:
        server.shutdown()
        provider.shutdown()
    if not handler.bodies:
        raise SystemExit(f"{fw.name}: no OTLP trace request received ({handler.other})")
    scrubbed = [scrub.scrub(b) for b in handler.bodies]
    scrubbed_logs = [scrub.scrub_logs(b) for b in handler.logs]
    for i, body in enumerate(scrubbed_logs):
        if left := scrub.logs_problems(body):
            raise SystemExit(f"{fw.name}: logs request {i} still holds {left}")
    for i, body in enumerate(scrubbed):
        if left := scrub.problems(body):
            raise SystemExit(f"{fw.name}: request {i} still holds {left}")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    written = []
    for i, body in enumerate(scrubbed):
        path = out / _label(body, i)
        path.write_bytes(body)
        written.append(path)
    (out / "attributes.json").write_text(attributes.dump(attributes.summarize(scrubbed)))
    logs_out = out.parent.parent / f"{out.parent.name}-logs" / out.name
    if logs_out.exists():
        shutil.rmtree(logs_out)
    if scrubbed_logs:
        logs_out.mkdir(parents=True)
        for i, body in enumerate(scrubbed_logs):
            path = logs_out / f"logs-{i:02d}.pb"
            path.write_bytes(body)
            written.append(path)
    (out / "versions.json").write_text(json.dumps(json.loads(versions), indent=2) + "\n")
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("framework", nargs="*", help=", ".join(FRAMEWORKS))
    parser.add_argument("--all", action="store_true", help="capture every agent framework")
    parser.add_argument("--group", help="capture every framework of this group (openllmetry)")
    parser.add_argument("--latest", action="store_true", help="latest releases, not the pins")
    parser.add_argument("--out-root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument(
        "--compare",
        action="store_true",
        help="then diff each attributes.json with the committed one (exit 1 on change)",
    )
    args = parser.parse_args()
    group = "frameworks" if args.all else args.group
    by_group = [n for n, f in FRAMEWORKS.items() if f.group == group]
    names = by_group if group else args.framework
    if args.latest:
        # Captures of a fixed old release have no latest form.
        names = [n for n in names if FRAMEWORKS[n].canary]
    if not names:
        parser.error("name a framework or pass --all or --group")
    if unknown := [n for n in names if n not in FRAMEWORKS]:
        parser.error(f"unknown framework(s): {unknown}")
    for name in names:
        for path in capture(FRAMEWORKS[name], args.out_root / name, args.latest):
            print(path)
    if args.compare:
        return compare(names, args.out_root)
    return 0


def compare(names: list[str], root: Path) -> int:
    """Print what changed in the attribute sets; 1 if anything did."""
    changed = 0
    for name in names:
        old_path = DEFAULT_ROOT / name / "attributes.json"
        old = old_path.read_text().splitlines(keepends=True) if old_path.exists() else []
        new = (root / name / "attributes.json").read_text().splitlines(keepends=True)
        diff = list(difflib.unified_diff(old, new, f"committed/{name}", f"latest/{name}", n=2))
        versions = json.loads((root / name / "versions.json").read_text())
        print(f"## {name}: {'changed' if diff else 'unchanged'} ({versions})")
        if diff:
            changed += 1
            sys.stdout.writelines(diff)
    return 1 if changed else 0


if __name__ == "__main__":
    raise SystemExit(main())
