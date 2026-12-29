# SPDX-License-Identifier: Apache-2.0
"""A real undenia-gateway on loopback, for the gateway tests and the end-to-end check.

Starts ``undenia-gateway serve`` with a throw-away key, data directory and
token key, its LLM proxy pointing at a fake provider (optional), mints
gateway tokens, exports the journal and verifies it with ``undenia-verify``
and ``undenia-verify-py``.
"""

from __future__ import annotations

import gzip
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def otlp_body(handler: BaseHTTPRequestHandler) -> bytes:
    """The body of a request: Node's exporter sends it chunked, maybe gzipped."""
    if handler.headers.get("transfer-encoding", "").lower() == "chunked":
        raw = b""
        while size := int(handler.rfile.readline().strip() or b"0", 16):
            raw += handler.rfile.read(size)
            handler.rfile.readline()
        handler.rfile.readline()
    else:
        raw = handler.rfile.read(int(handler.headers.get("content-length", "0")))
    return gzip.decompress(raw) if handler.headers.get("content-encoding") == "gzip" else raw


def node_env(**extra: str) -> dict[str, str]:
    """The environment of the app, without the caller's own telemetry settings."""
    skip = ("OTEL_", "OPENAI_", "VOLTAGENT_")
    return {**{k: v for k, v in os.environ.items() if not k.startswith(skip)}, **extra}


def bin_dir() -> Path | None:
    """``UNDENIA_BIN_DIR``, else ``target/debug`` of the repository, if it holds both binaries."""
    candidates = [os.environ.get("UNDENIA_BIN_DIR", "")]
    candidates.append(str(Path(__file__).resolve().parents[3] / "target" / "debug"))
    target = os.environ.get("CARGO_TARGET_DIR")
    if target:
        candidates.append(str(Path(target) / "debug"))
    for c in candidates:
        if c and all((Path(c) / b).is_file() for b in ("undenia-gateway", "undenia-verify")):
            return Path(c).resolve()
    return None


class Gateway:
    """One gateway process. Use as a context manager."""

    def __init__(
        self, bins: Path, provider_port: int | None = None, provider_key: str = ""
    ) -> None:
        self.bins = bins
        self.work = Path(tempfile.mkdtemp(prefix="undenia-voltagent-"))
        self.port, self.admin_port = free_port(), free_port()
        self.env = {
            **os.environ,
            "UNDENIA_GATEWAY_SIGNING_KEY": self._keygen(),
            "UNDENIA_GATEWAY_TOKEN_KEY": self._keygen(),
            "UNDENIA_GATEWAY_ADMIN_TOKEN": self._keygen() + self._keygen(),
            "FAKE_PROVIDER_KEY": provider_key or "unused",
        }
        upstream = ""
        if provider_port is not None:
            upstream = f"""upstreams:
  - name: openai
    kind: openai
    base_url: http://127.0.0.1:{provider_port}
    api_key: {{ env: FAKE_PROVIDER_KEY }}
"""
        self.config = self.work / "gateway.yaml"
        self.config.write_text(
            f"""listen: 127.0.0.1:{self.port}
admin_listen: 127.0.0.1:{self.admin_port}
data_dir: {self.work / "data"}
identity:
  signing_key: {{ env: UNDENIA_GATEWAY_SIGNING_KEY }}
auth:
  token_key: {{ env: UNDENIA_GATEWAY_TOKEN_KEY }}
admin:
  token: {{ env: UNDENIA_GATEWAY_ADMIN_TOKEN }}
{upstream}recording:
  store_bodies: false
  checkpoint_every_secs: 1
sink:
  kind: none
"""
        )
        self.proc: subprocess.Popen[bytes] | None = None
        self.url = f"http://127.0.0.1:{self.port}"

    def _keygen(self) -> str:
        out = subprocess.run(
            [str(self.bins / "undenia-gateway"), "keygen"], check=True, capture_output=True
        )
        return out.stdout.decode().strip()

    def _cli(self, *args: str) -> bytes:
        return subprocess.run(
            [str(self.bins / "undenia-gateway"), *args, "--config", str(self.config)],
            check=True,
            capture_output=True,
            env=self.env,
        ).stdout

    def token(self, agent: str, ttl: int = 3600) -> str:
        """A gateway token for ``agent``."""
        return (
            self._cli("token", "--agent", agent, "--name", agent, "--ttl", str(ttl))
            .decode()
            .strip()
        )

    def __enter__(self) -> Gateway:
        log = (self.work / "gateway.log").open("wb")
        self.proc = subprocess.Popen(
            [str(self.bins / "undenia-gateway"), "serve", "--config", str(self.config)],
            env=self.env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                urllib.request.urlopen(f"{self.url}/healthz", timeout=2).read()
            except urllib.error.HTTPError:
                break
            except OSError:
                time.sleep(0.2)
            else:
                break
        else:
            raise RuntimeError("gateway did not start")
        return self

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            time.sleep(1.5)  # checkpoint (every second)
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def send(self, token: str, body: bytes, compress: bool = False) -> tuple[int, bytes]:
        """POST one OTLP protobuf request to the receiver."""
        headers = {"content-type": "application/x-protobuf", "authorization": f"Bearer {token}"}
        if compress:
            body = gzip.compress(body)
            headers["content-encoding"] = "gzip"
        req = urllib.request.Request(
            f"{self.url}/v1/otlp/traces", data=body, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as err:
            return err.code, err.read()

    def export(self) -> Path:
        """Stop the gateway, export its journal, return the export path."""
        self.stop()
        path = self.work / "export.jsonl"
        path.write_bytes(self._cli("export"))
        return path

    def verify(self, export: Path) -> tuple[bool, bool, str]:
        """Run both verifiers; ``(rust intact, python intact, their output)``."""
        identity = json.loads(self._cli("identity"))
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
            [str(self.bins / "undenia-verify"), str(export), "--keys", str(keys)],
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

    def cleanup(self) -> None:
        shutil.rmtree(self.work, ignore_errors=True)


def events(export: Path) -> list[dict[str, Any]]:
    """Every event of an export (checkpoints and headers left out)."""
    out = [json.loads(line) for line in export.read_bytes().splitlines() if line.strip()]
    return [e for e in out if "kind" in e]


def declared(evts: list[dict[str, Any]], via: str | None = None) -> list[dict[str, Any]]:
    """Declared events, optionally of one ``via.name`` (the app's ``service.name``)."""
    return [
        e
        for e in evts
        if e["data"].get("source") == "declared"
        and (via is None or e["data"].get("via", {}).get("name") == via)
    ]
