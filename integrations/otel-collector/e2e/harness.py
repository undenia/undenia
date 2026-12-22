# SPDX-License-Identifier: Apache-2.0
"""Processes of the end-to-end check: undenia-gateway and the OpenTelemetry Collector.

Everything listens on loopback. The Collector is the official contrib
distribution, run either as a binary (``otelcol-contrib``, extracted from the
official image or release archive) or as the official container image with
``docker run --network host``.
"""

from __future__ import annotations

import gzip
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

CONFIG = Path(__file__).resolve().parent.parent / "config"
TOKEN_AGENT = "otel-collector-prod"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_http(url: str, timeout: float = 60.0, proc: subprocess.Popen[bytes] | None = None) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"process exited ({proc.returncode}) before {url} answered")
        try:
            urllib.request.urlopen(url, timeout=2).read()
        except urllib.error.HTTPError:
            return
        except OSError:
            time.sleep(0.3)
        else:
            return
    raise RuntimeError(f"timeout waiting for {url}")


def stop(proc: subprocess.Popen[bytes], timeout: float = 30) -> None:
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@dataclass
class Gateway:
    """undenia-gateway on loopback, with a fake OpenAI upstream."""

    bin_dir: Path
    work: Path
    provider_port: int
    provider_key: str
    port: int = field(default_factory=free_port)
    admin_port: int = field(default_factory=free_port)
    proc: subprocess.Popen[bytes] | None = None
    env: dict[str, str] = field(default_factory=dict)
    starts: int = 0

    @property
    def gateway_bin(self) -> Path:
        return (self.bin_dir / "undenia-gateway").resolve()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def config(self) -> Path:
        return self.work / "gateway.yaml"

    def setup(self) -> None:
        def keygen() -> str:
            out = subprocess.run([str(self.gateway_bin), "keygen"], check=True, capture_output=True)
            return out.stdout.decode().strip()

        self.env = {
            **os.environ,
            "UNDENIA_GATEWAY_SIGNING_KEY": keygen(),
            "UNDENIA_GATEWAY_TOKEN_KEY": keygen(),
            "UNDENIA_GATEWAY_ADMIN_TOKEN": keygen() + keygen(),
            "FAKE_PROVIDER_KEY": self.provider_key,
        }
        self.config.write_text(
            f"""listen: 127.0.0.1:{self.port}
admin_listen: 127.0.0.1:{self.admin_port}
data_dir: {self.work / "gateway-data"}
identity:
  signing_key: {{ env: UNDENIA_GATEWAY_SIGNING_KEY }}
auth:
  token_key: {{ env: UNDENIA_GATEWAY_TOKEN_KEY }}
admin:
  token: {{ env: UNDENIA_GATEWAY_ADMIN_TOKEN }}
upstreams:
  - name: openai
    kind: openai
    base_url: http://127.0.0.1:{self.provider_port}
    api_key: {{ env: FAKE_PROVIDER_KEY }}
recording:
  store_bodies: false
  checkpoint_every_secs: 1
sink:
  kind: none
"""
        )

    def token(self, agent: str = TOKEN_AGENT) -> str:
        out = subprocess.run(
            [
                str(self.gateway_bin),
                "token",
                "--config",
                str(self.config),
                "--agent",
                agent,
                "--name",
                "Production collector",
                "--ttl",
                "3600",
            ],
            check=True,
            capture_output=True,
            env=self.env,
        )
        return out.stdout.decode().strip()

    def start(self) -> None:
        self.starts += 1
        log = (self.work / f"gateway-{self.starts}.log").open("wb")
        self.proc = subprocess.Popen(
            [str(self.gateway_bin), "serve", "--config", str(self.config)],
            env=self.env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        wait_http(f"{self.url}/healthz", proc=self.proc)

    def stop(self) -> None:
        if self.proc is not None:
            time.sleep(2.5)  # let a checkpoint (every second) cover the last events
            stop(self.proc)
            self.proc = None

    def export(self) -> bytes:
        out = subprocess.run(
            [str(self.gateway_bin), "export", "--config", str(self.config)],
            check=True,
            capture_output=True,
            env=self.env,
        )
        return out.stdout

    def verify(self, export: Path) -> tuple[bool, bool, str]:
        """Run undenia-verify and undenia-verify-py on an export."""
        identity = json.loads(
            subprocess.run(
                [str(self.gateway_bin), "identity", "--config", str(self.config)],
                check=True,
                capture_output=True,
                env=self.env,
            ).stdout
        )
        keys = self.work / "keys.json"
        keys.write_text(
            json.dumps(
                {
                    "v": 2,
                    "sensors": {
                        identity["sensor"]: [
                            {"key": identity["public_key"], "from_seq": 0, "until_seq": None}
                        ]
                    },
                }
            )
        )
        rust = subprocess.run(
            [str((self.bin_dir / "undenia-verify").resolve()), str(export), "--keys", str(keys)],
            capture_output=True,
            text=True,
            check=False,
        )
        py = subprocess.run(
            [sys.executable, "-m", "undenia.cli", str(export), "--keys", str(keys)],
            capture_output=True,
            text=True,
            check=False,
        )
        return rust.returncode == 0, py.returncode == 0, rust.stdout + py.stdout


def existing_config(path: Path, otlp_port: int, health_port: int, backend: Path) -> Path:
    """The team's existing Collector configuration: OTLP in, a file backend out.

    The file exporter stands for the team's tracing backend (Jaeger, Tempo, a
    vendor...): the tests check it still receives every span.
    """
    path.write_text(
        f"""extensions:
  health_check:
    endpoint: 127.0.0.1:{health_port}
receivers:
  otlp:
    protocols:
      http:
        endpoint: 127.0.0.1:{otlp_port}
exporters:
  file/backend:
    path: {backend}
    flush_interval: 100ms
service:
  extensions: [health_check]
  telemetry:
    metrics:
      level: none
  pipelines:
    traces:
      receivers: [otlp]
      exporters: [file/backend]
"""
    )
    return path


@dataclass
class Collector:
    """One run of the official Collector with the team's config plus Undenia's."""

    mode: str  # "bin:<path>", "docker:<image>" or "compose:<compose file>"
    work: Path
    name: str
    endpoint: str
    token: str
    overlays: tuple[str, ...] = ("undenia.yaml",)
    otlp_port: int = field(default_factory=free_port)
    health_port: int = field(default_factory=free_port)
    proc: subprocess.Popen[bytes] | None = None

    @property
    def backend(self) -> Path:
        return self.work / f"backend-{self.name}.jsonl"

    @property
    def log(self) -> Path:
        return self.work / f"collector-{self.name}.log"

    @property
    def otlp_url(self) -> str:
        return f"http://127.0.0.1:{self.otlp_port}/v1/traces"

    def command(self) -> list[str]:
        base = existing_config(
            self.work / f"existing-{self.name}.yaml", self.otlp_port, self.health_port, self.backend
        )
        kind, _, target = self.mode.partition(":")
        if kind == "bin":
            args = [target, "--config", str(base)]
            args += [a for o in self.overlays for a in ("--config", str(CONFIG / o))]
            return args
        if kind == "docker":
            args = [
                "docker",
                "run",
                "--rm",
                "--name",
                f"undenia-e2e-{self.name}-{os.getpid()}",
                "--network",
                "host",
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "-e",
                "UNDENIA_ENDPOINT",
                "-e",
                "UNDENIA_TOKEN",
                "-v",
                f"{self.work}:{self.work}",
                "-v",
                f"{CONFIG}:/etc/undenia:ro",
                target,
                "--config",
                str(base),
            ]
            args += [a for o in self.overlays for a in ("--config", f"/etc/undenia/{o}")]
            return args
        if kind == "compose":
            override = self.work / f"compose-{self.name}.override.yaml"
            mounts = [f"{self.work}:{self.work}"]
            mounts += [f"{CONFIG / o}:/etc/otelcol/{o}:ro" for o in self.overlays]
            command = [f"--config={base}"] + [f"--config=/etc/otelcol/{o}" for o in self.overlays]
            # YAML is a superset of JSON: each value is written as a JSON string.
            lines = [
                "services:",
                "  otel-collector:",
                "    network_mode: host",
                "    ports: !reset []",
                f"    user: {json.dumps(f'{os.getuid()}:{os.getgid()}')}",
                f"    command: {json.dumps(command)}",
                f"    volumes: {json.dumps(mounts)}",
            ]
            override.write_text("\n".join(lines) + "\n")
            return [
                "docker",
                "compose",
                "-p",
                self.project,
                "-f",
                target,
                "-f",
                str(override),
                "up",
                "--no-log-prefix",
                "--abort-on-container-exit",
            ]
        raise ValueError(f"unknown collector mode {self.mode!r}")

    @property
    def project(self) -> str:
        return f"undenia-e2e-{self.name}-{os.getpid()}"

    def start(self) -> None:
        env = {**os.environ, "UNDENIA_ENDPOINT": self.endpoint, "UNDENIA_TOKEN": self.token}
        out = self.log.open("wb")
        self.proc = subprocess.Popen(self.command(), env=env, stdout=out, stderr=subprocess.STDOUT)
        try:
            wait_http(f"http://127.0.0.1:{self.health_port}/", timeout=120, proc=self.proc)
        except RuntimeError:
            self.stop()
            sys.stderr.write(self.log.read_text(errors="replace")[-4000:])
            raise

    def stop(self) -> None:
        if self.proc is None:
            return
        if self.mode.startswith("docker:") and shutil.which("docker"):
            subprocess.run(
                ["docker", "stop", "-t", "30", f"undenia-e2e-{self.name}-{os.getpid()}"],
                capture_output=True,
                check=False,
            )
        if self.mode.startswith("compose:") and shutil.which("docker"):
            subprocess.run(
                ["docker", "compose", "-p", self.project, "down", "-t", "30"],
                capture_output=True,
                check=False,
                env={**os.environ, "UNDENIA_ENDPOINT": self.endpoint, "UNDENIA_TOKEN": self.token},
            )
        stop(self.proc, timeout=40)
        self.proc = None


class _Capture(BaseHTTPRequestHandler):
    bodies: list[tuple[str, bytes]]

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("content-length", "0")))
        if self.headers.get("content-encoding") == "gzip":
            raw = gzip.decompress(raw)
        self.bodies.append((self.headers.get("authorization", ""), raw))
        self.send_response(200)
        self.send_header("content-type", "application/x-protobuf")
        self.send_header("content-length", "0")
        self.end_headers()


def capture_server() -> tuple[ThreadingHTTPServer, list[tuple[str, bytes]]]:
    """A loopback OTLP/HTTP endpoint that keeps what the Collector forwards.

    Returns the server (``server_port``) and the list of
    ``(authorization header, decompressed protobuf body)`` it fills.
    """
    bodies: list[tuple[str, bytes]] = []
    handler = type("Capture", (_Capture,), {"bodies": bodies})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, bodies
