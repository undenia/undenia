# SPDX-License-Identifier: Apache-2.0
"""Capture the OTLP requests Strands Agents really sends, as test fixtures.

Runs the Python app ``e2e/app.py`` or the TypeScript app ``typescript/app.ts``
(four cases: tool call, streamed call, failed model call, failed tool call)
with one export per span (``APP_SETUP=simple``), for a Strands release
installed in a throw-away environment (``uv run --with`` for Python, a
temporary ``npm install`` for TypeScript), once per convention mode (``default`` and ``latest`` =
``OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental``). The OTLP
requests land on a local capture server; the model is ``e2e/fake_provider.py``
(loopback, no real provider, no real key).

Every request is scrubbed with the scrubber of the receiver's capture harness
(``gateway/tests/otlp/capture/scrub.py``: canaries become ``MARK``, the key,
paths and host name are replaced, resource attributes reduced to
``service.*`` / ``telemetry.*``), checked, and written to
``tests/fixtures/<py|ts>-<release>-<mode>/NN-<span>.pb`` with ``attributes.json``
(attribute keys and event names per span class, what the weekly canary
diffs) and ``versions.json``.

Usage (from integrations/strands)::

    uv run --no-sync python fixtures/capture.py py:1.70.0 py:1.19.0 ts:1.29.0 ts:1.0.0
    uv run --no-sync python fixtures/capture.py py:latest --out /tmp/latest --compare py:1.70.0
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
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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

import fake_provider

FIXTURES = ROOT / "tests" / "fixtures"
PYTHON = os.environ.get("CAPTURE_PYTHON", "3.13")
OTEL = ("opentelemetry-sdk", "opentelemetry-exporter-otlp-proto-http")
MODES = {"default": "", "latest": "gen_ai_latest_experimental"}


class _Capture(BaseHTTPRequestHandler):
    bodies: list[bytes]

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
        self.bodies.append(raw)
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
    first = re.sub(r"[^a-z0-9]+", "-", (names[0] if names else "empty").lower()).strip("-")
    return f"{index:02d}-{first[:40] or 'span'}.pb"


def _python(release: str) -> list[str]:
    spec = "strands-agents[openai,otel]" + ("" if release == "latest" else f"=={release}")
    cmd = ["uv", "run", "--no-project", "--isolated", "--python", PYTHON, "--with", spec]
    for dist in OTEL:
        cmd += ["--with", dist]
    if release == "latest":
        cmd.append("--refresh")
    return [*cmd, "python"]


def _npm_view(spec: str, field: str) -> Any:
    out = subprocess.run(
        ["npm", "view", spec, field, "--json"], check=True, capture_output=True, text=True
    ).stdout
    return json.loads(out) if out.strip() else None


def _node_app(release: str, work: Path) -> tuple[list[str], dict[str, str]]:
    """Install a Strands TypeScript release with the OpenTelemetry packages its peers allow.

    Returns the command running ``app.ts`` and the versions installed.
    """
    pkg = "@strands-agents/sdk"
    version = str(_npm_view(f"{pkg}@{release}", "version"))
    peers: dict[str, str] = _npm_view(f"{pkg}@{version}", "peerDependencies") or {}
    deps = {pkg: version}
    for name in ("openai", "zod"):
        deps[name] = peers[name]
    for name, spec in peers.items():
        if name.startswith("@opentelemetry/") and name != "@opentelemetry/baggage-span-processor":
            deps[name] = spec
    # The app captures OTLP/protobuf; same release line as the HTTP exporter.
    deps["@opentelemetry/exporter-trace-otlp-proto"] = peers[
        "@opentelemetry/exporter-trace-otlp-http"
    ]
    work.mkdir(parents=True, exist_ok=True)
    (work / "package.json").write_text(
        json.dumps({"private": True, "type": "module", "dependencies": deps}, indent=2)
    )
    subprocess.run(
        ["npm", "install", "--no-audit", "--no-fund", "--ignore-scripts"],
        cwd=work,
        check=True,
        timeout=900,
    )
    shutil.copy(ROOT / "typescript" / "app.ts", work / "app.ts")
    installed = {}
    for name in (pkg, "openai", "@opentelemetry/sdk-trace-base"):
        meta = json.loads((work / "node_modules" / name / "package.json").read_text())
        installed[name] = str(meta["version"])
    return ["node", str(work / "app.ts")], installed


def capture(target: str, mode: str, out: Path) -> list[Path]:
    lang, release = target.split(":", 1)
    otlp_port, provider_port = _free_port(), _free_port()
    handler: type[_Capture] = type("Capture", (_Capture,), {"bodies": []})
    server = ThreadingHTTPServer(("127.0.0.1", otlp_port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    provider = fake_provider.start(provider_port)
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "OPENAI_"))},
        "APP_SETUP": "simple",
        "OPENAI_BASE_URL": f"http://127.0.0.1:{provider_port}/v1",
        "OPENAI_API_KEY": scrub.API_KEY,
        "OTEL_SERVICE_NAME": "fixture-app",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://127.0.0.1:{otlp_port}/v1/traces",
        "OTEL_SEMCONV_STABILITY_OPT_IN": MODES[mode],
        "PYTHONUNBUFFERED": "1",
    }
    work = Path(tempfile.mkdtemp(prefix="strands-capture-"))
    try:
        if lang == "ts":
            cmd, installed = _node_app(release, work)
            versions = json.dumps(installed)
        else:
            cmd = [*_python(release), str(ROOT / "e2e" / "app.py")]
            versions = subprocess.run(
                [
                    *_python(release),
                    str(HARNESS / "apps" / "_versions.py"),
                    "strands-agents",
                    "openai",
                ],
                env=env,
                check=True,
                timeout=300,
                capture_output=True,
                text=True,
            ).stdout
        subprocess.run(cmd, env=env, check=True, timeout=900, cwd=work)
    finally:
        server.shutdown()
        provider.shutdown()
        shutil.rmtree(work, ignore_errors=True)
    if not handler.bodies:
        raise SystemExit(f"{target}/{mode}: no OTLP request received")
    scrubbed = [scrub.scrub(b) for b in handler.bodies]
    for i, body in enumerate(scrubbed):
        if left := scrub.problems(body):
            raise SystemExit(f"{target}/{mode}: request {i} still holds {left}")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    written = []
    for i, body in enumerate(scrubbed):
        path = out / _label(body, i)
        path.write_bytes(body)
        written.append(path)
    (out / "attributes.json").write_text(attributes.dump(attributes.summarize(scrubbed)))
    (out / "versions.json").write_text(json.dumps(json.loads(versions), indent=2) + "\n")
    return written


def dirname(target: str) -> str:
    return target.replace(":", "-")


def compare(new_root: Path, target: str, committed: str) -> int:
    """Print what changed in the attribute sets against a committed capture; 1 if anything."""
    changed = 0
    for mode in MODES:
        old_path = FIXTURES / f"{dirname(committed)}-{mode}" / "attributes.json"
        new_path = new_root / f"{dirname(target)}-{mode}"
        old = old_path.read_text().splitlines(keepends=True)
        new = (new_path / "attributes.json").read_text().splitlines(keepends=True)
        diff = list(difflib.unified_diff(old, new, str(old_path), str(new_path), n=2))
        versions = json.loads((new_path / "versions.json").read_text())
        print(f"## {mode}: {'changed' if diff else 'unchanged'} ({versions})")
        if diff:
            changed += 1
            sys.stdout.writelines(diff)
    return 1 if changed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument(
        "targets", nargs="+", help="py:<release>, ts:<release> (release may be 'latest')"
    )
    parser.add_argument("--out", type=Path, default=FIXTURES)
    parser.add_argument("--compare", metavar="COMMITTED", help="diff with this committed capture")
    args = parser.parse_args()
    for target in args.targets:
        if not target.startswith(("py:", "ts:")):
            parser.error(f"not py:<release> or ts:<release>: {target}")
        for mode in MODES:
            for path in capture(target, mode, args.out / f"{dirname(target)}-{mode}"):
                print(path)
    if args.compare:
        return max(compare(args.out, t, args.compare) for t in args.targets)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
