# SPDX-License-Identifier: Apache-2.0
"""Processes of the agentgateway tests: undenia-gateway, agentgateway and a client.

Everything listens on loopback. agentgateway is the official release binary
(``agentgateway-linux-amd64``) or the official image
(``cr.agentgateway.dev/agentgateway``, run with ``--network host``). The
configuration files under ``config/`` and ``examples/`` are used as shipped:
every address and secret in them comes from an environment variable, which
agentgateway expands when it loads the file.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
EXAMPLES = ROOT / "examples"
MCP_PROTOCOL = "2025-06-18"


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


# --- undenia-gateway -------------------------------------------------------------


@dataclass
class Gateway:
    """undenia-gateway on loopback, in front of a fake OpenAI provider and MCP server."""

    bin_dir: Path
    work: Path
    provider_port: int
    mcp_port: int
    provider_key: str
    policy: str | None = None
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
            "UNDENIA_GATEWAY_BODY_KEY": keygen(),
            "FAKE_PROVIDER_KEY": self.provider_key,
        }
        policy = ""
        if self.policy is not None:
            (self.work / "policy.yaml").write_text(self.policy)
            policy = f"  policy_file: {self.work / 'policy.yaml'}\n"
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
mcp:
  servers:
    - name: billing
      url: http://127.0.0.1:{self.mcp_port}/mcp
  allowed_hosts: [localhost, 127.0.0.1]
{policy}approvals:
  timeout_secs: 5
recording:
  store_bodies: true
  body_key: {{ env: UNDENIA_GATEWAY_BODY_KEY }}
  checkpoint_every_secs: 1
sink:
  kind: none
"""
        )

    def token(self, agent: str, name: str | None = None) -> str:
        out = subprocess.run(
            [
                str(self.gateway_bin),
                "token",
                "--config",
                str(self.config),
                "--agent",
                agent,
                "--name",
                name or agent,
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

    def logs(self) -> bytes:
        return b"".join(p.read_bytes() for p in sorted(self.work.glob("gateway-*.log")))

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


# --- agentgateway ------------------------------------------------------------------


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict):
        raise TypeError(f"{path}: not a mapping")
    return data


def test_overlay(admin_port: int, readiness_port: int, stats_port: int) -> dict[str, Any]:
    """Settings the tests add to every configuration: loopback admin ports, no IPv6.

    CI runners and containers often have no IPv6; the shipped files keep
    agentgateway's defaults.
    """
    return {
        "config": {
            "enableIpv6": False,
            "adminAddr": f"127.0.0.1:{admin_port}",
            "readinessAddr": f"127.0.0.1:{readiness_port}",
            "statsAddr": f"127.0.0.1:{stats_port}",
            "logging": {"format": "json"},
        }
    }


def merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge two configuration mappings (maps merged, other values replaced)."""
    out = dict(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = v
    return out


@dataclass
class Agentgateway:
    """One run of agentgateway with one of the shipped configurations."""

    mode: str  # "bin:<path>", "docker:<image>" or "compose:<compose file>"
    work: Path
    name: str
    config: dict[str, Any]
    env: dict[str, str]
    admin_port: int = field(default_factory=free_port)
    readiness_port: int = field(default_factory=free_port)
    stats_port: int = field(default_factory=free_port)
    proc: subprocess.Popen[bytes] | None = None

    @property
    def config_file(self) -> Path:
        return self.work / f"agentgateway-{self.name}.yaml"

    @property
    def log(self) -> Path:
        return self.work / f"agentgateway-{self.name}.log"

    def write_config(self) -> Path:
        cfg = merge(
            self.config, test_overlay(self.admin_port, self.readiness_port, self.stats_port)
        )
        self.config_file.write_text(yaml.safe_dump(cfg, sort_keys=False))
        return self.config_file

    def command(self, *extra: str) -> list[str]:
        path = self.write_config()
        kind, _, target = self.mode.partition(":")
        if kind == "bin":
            return [target, "-f", str(path), *extra]
        if kind == "docker":
            args = [
                "docker",
                "run",
                "--rm",
                "--name",
                self.container,
                "--network",
                "host",
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "-v",
                f"{self.work}:{self.work}",
            ]
            for k in self.env:
                args += ["-e", k]
            return [*args, target, "-f", str(path), *extra]
        if kind == "compose":
            # The example as shipped, on the host network, with the test
            # configuration mounted over ../chain/config.yaml.
            override = self.work / f"compose-{self.name}.override.yaml"
            lines = [
                "services:",
                "  agentgateway:",
                "    network_mode: host",
                "    ports: !reset []",
                f"    user: {json.dumps(f'{os.getuid()}:{os.getgid()}')}",
                f"    volumes: {json.dumps([f'{path}:/etc/agentgateway/config.yaml:ro'])}",
            ]
            override.write_text("\n".join(lines) + "\n")
            return [
                "docker",
                "compose",
                "-p",
                self.container,
                "-f",
                target,
                "-f",
                str(override),
                "up",
                "--no-log-prefix",
                "--abort-on-container-exit",
            ]
        raise ValueError(f"unknown agentgateway mode {self.mode!r}")

    @property
    def container(self) -> str:
        return f"undenia-agw-{self.name}-{os.getpid()}"

    def validate(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            self.command("--validate-only"),
            env={**os.environ, **self.env},
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )

    def start(self) -> None:
        out = self.log.open("wb")
        self.proc = subprocess.Popen(
            self.command(), env={**os.environ, **self.env}, stdout=out, stderr=subprocess.STDOUT
        )
        try:
            wait_http(
                f"http://127.0.0.1:{self.readiness_port}/healthz/ready", timeout=120, proc=self.proc
            )
        except RuntimeError:
            self.stop()
            sys.stderr.write(self.log.read_text(errors="replace")[-4000:])
            raise

    def stop(self) -> None:
        if self.proc is None:
            return
        if self.mode.startswith("docker:"):
            subprocess.run(
                ["docker", "stop", "-t", "20", self.container], capture_output=True, check=False
            )
        if self.mode.startswith("compose:"):
            subprocess.run(
                ["docker", "compose", "-p", self.container, "down", "-t", "20"],
                capture_output=True,
                check=False,
                env={**os.environ, **self.env},
            )
        stop(self.proc, timeout=30)
        self.proc = None


# --- a client of agentgateway ----------------------------------------------------------


@dataclass
class Client:
    """A minimal HTTP client for the routes agentgateway serves (MCP, A2A, models)."""

    base: str
    headers: dict[str, str] = field(default_factory=dict)
    session: str | None = None
    next_id: int = 1

    def post(
        self, path: str, doc: Any, headers: dict[str, str] | None = None, timeout: float = 20
    ) -> tuple[int, dict[str, str], bytes]:
        hdrs = {
            "content-type": "application/json",
            "accept": "application/json, text/event-stream",
            **self.headers,
            **(headers or {}),
        }
        req = urllib.request.Request(self.base + path, data=json.dumps(doc).encode(), headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
        except urllib.error.HTTPError as e:
            return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()

    def chat(self, model: str, prompt: str, *, stream: bool = False) -> tuple[int, bytes]:
        doc: dict[str, Any] = {"model": model, "messages": [{"role": "user", "content": prompt}]}
        if stream:
            doc["stream"] = True
            doc["stream_options"] = {"include_usage": True}
        status, _, body = self.post("/v1/chat/completions", doc)
        return status, body

    # MCP (Streamable HTTP)

    def _mcp_headers(self) -> dict[str, str]:
        h = {"mcp-protocol-version": MCP_PROTOCOL}
        if self.session:
            h["mcp-session-id"] = self.session
        return h

    def mcp(self, path: str, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send one JSON-RPC request; returns the JSON-RPC answer (SSE or JSON)."""
        rid = self.next_id
        self.next_id += 1
        doc: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            doc["params"] = params
        status, headers, body = self.post(path, doc, self._mcp_headers())
        if status != 200:
            raise RuntimeError(f"{method}: HTTP {status}: {body[:300]!r}")
        if "mcp-session-id" in headers:
            self.session = headers["mcp-session-id"]
        return parse_jsonrpc(body, rid)

    def mcp_initialize(self, path: str) -> dict[str, Any]:
        self.session = None
        out = self.mcp(
            path,
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "undenia-agw-e2e", "version": "1.0.0"},
            },
        )
        self.post(
            path, {"jsonrpc": "2.0", "method": "notifications/initialized"}, self._mcp_headers()
        )
        return out

    def call_tool(self, path: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self.mcp(path, "tools/call", {"name": name, "arguments": arguments})

    # A2A (JSON-RPC)

    def a2a_send(self, path: str, text: str, context_id: str) -> tuple[int, dict[str, Any]]:
        doc = {
            "jsonrpc": "2.0",
            "id": f"a2a-{self.next_id}",
            "method": "message/send",
            "params": {
                "message": {
                    "role": "user",
                    "messageId": f"m-{self.next_id}",
                    "contextId": context_id,
                    "parts": [{"kind": "text", "text": text}],
                }
            },
        }
        self.next_id += 1
        status, _, body = self.post(path, doc)
        return status, json.loads(body)


def parse_jsonrpc(body: bytes, rid: int) -> dict[str, Any]:
    """The JSON-RPC message with id ``rid`` from a JSON or Server-Sent Events body."""
    text = body.decode()
    candidates: list[str] = []
    if text.lstrip().startswith("{"):
        candidates.append(text)
    else:
        candidates += [ln[5:].strip() for ln in text.splitlines() if ln.startswith("data:")]
    for c in candidates:
        if not c:
            continue
        msg = json.loads(c)
        if isinstance(msg, dict) and msg.get("id") == rid:
            return msg
    raise RuntimeError(f"no JSON-RPC answer {rid} in {text[:300]!r}")
