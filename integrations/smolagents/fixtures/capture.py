# SPDX-License-Identifier: Apache-2.0
"""Capture the OTLP requests smolagents really sends, as test fixtures.

Runs ``e2e/app.py`` (four cases) with a release installed in a throw-away
environment (``uv run --with``). The OTLP requests land on a local server; the
model is ``e2e/fake_provider.py``: no network beyond loopback, no key. Every
request is scrubbed with the scrubber of the receiver's capture harness
(``gateway/tests/otlp/capture/scrub.py``), checked, and written to
``tests/fixtures/<release>/`` with ``attributes.json`` (what the weekly run
compares) and ``versions.json``.

Usage (from integrations/smolagents)::

    uv run --no-sync python fixtures/capture.py 1.26.2:0.1.57 1.24.0:0.1.33
    uv run --no-sync python fixtures/capture.py latest --out /tmp/latest --compare 1.26.2
"""

from __future__ import annotations

import argparse
import difflib
import gzip
import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT.parents[1] / "gateway" / "tests" / "otlp" / "capture"
sys.path.insert(0, str(ROOT / "e2e"))
# After e2e/: the harness has a fake provider of its own.
sys.path.append(str(HARNESS))

import attributes
import scrub

import fake_provider
import harness

FIXTURES = ROOT / "tests" / "fixtures"
PACKAGE = "smolagents[openai]"
INSTRUMENTATION = "openinference-instrumentation-smolagents"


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


def _uv(target: str) -> list[str]:
    release, _, instrumentation = target.partition(":")
    pins = [PACKAGE, INSTRUMENTATION]
    if release != "latest":
        pins = [f"{PACKAGE}=={release}", f"{INSTRUMENTATION}=={instrumentation}"]
    pins += ["openai", "opentelemetry-sdk", "opentelemetry-exporter-otlp-proto-http"]
    cmd = ["uv", "run", "--no-project", "--isolated", "--python", "3.13"]
    for pin in pins:
        cmd += ["--with", pin]
    return [*cmd, *(["--refresh"] if release == "latest" else []), "python"]


def capture(target: str, out: Path) -> None:
    port = harness.free_port()
    handler: type[_Capture] = type("Capture", (_Capture,), {"bodies": []})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    provider = fake_provider.start(harness.free_port())
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "OPENAI_"))},
        "OPENAI_BASE_URL": f"http://127.0.0.1:{provider.server_address[1]}/v1",
        "OPENAI_API_KEY": scrub.API_KEY,
        "OTEL_SERVICE_NAME": "fixture-app",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://127.0.0.1:{port}/v1/traces",
    }
    names = ["smolagents", INSTRUMENTATION, "openai"]
    try:
        versions = subprocess.run(
            [*_uv(target), str(HARNESS / "apps" / "_versions.py"), *names],
            env=env,
            check=True,
            timeout=300,
            capture_output=True,
            text=True,
        ).stdout
        app = [*_uv(target), str(ROOT / "e2e" / "app.py")]
        subprocess.run(app, env=env, check=True, timeout=300)
    finally:
        server.shutdown()
        provider.shutdown()
    if not handler.bodies:
        raise SystemExit(f"{target}: no OTLP request received")
    scrubbed = [scrub.scrub(b) for b in handler.bodies]
    for i, body in enumerate(scrubbed):
        if left := scrub.problems(body):
            raise SystemExit(f"{target}: request {i} still holds {left}")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for i, body in enumerate(scrubbed):
        (out / f"{i:02d}.pb").write_bytes(body)
    (out / "attributes.json").write_text(attributes.dump(attributes.summarize(scrubbed)))
    (out / "versions.json").write_text(json.dumps(json.loads(versions), indent=2) + "\n")
    print(out)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("targets", nargs="+", help="<release>:<instrumentation release> or latest")
    parser.add_argument("--out", type=Path, default=FIXTURES)
    parser.add_argument("--compare", metavar="RELEASE", help="compare with this committed capture")
    args = parser.parse_args()
    changed = False
    for target in args.targets:
        new = args.out / target.partition(":")[0]
        capture(target, new)
        if args.compare:
            old = FIXTURES / args.compare / "attributes.json"
            diff = list(
                difflib.unified_diff(
                    old.read_text().splitlines(keepends=True),
                    (new / "attributes.json").read_text().splitlines(keepends=True),
                    "committed",
                    target,
                )
            )
            sys.stdout.writelines(diff)
            changed = changed or bool(diff)
    return 1 if changed else 0


if __name__ == "__main__":
    raise SystemExit(main())
