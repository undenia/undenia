# SPDX-License-Identifier: Apache-2.0
"""Run a real ContextForge gateway, with the plugin, in front of the MCP server."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
USER = "erin.example@corp.test"
JWT_KEY = "test-only-jwt-key-0123456789abcdef0123456789"
PASSWORD = "Test-Only-Pa55-word!"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def jwt() -> str:
    """An administrator's token, signed with the test key."""
    now = int(time.time())
    claims = {
        "sub": USER,
        "iss": "mcpgateway",
        "aud": "mcpgateway-api",
        "iat": now,
        "exp": now + 3600,
        "jti": f"test-{now}",
        "is_admin": True,
        "teams": None,
    }
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = _b64(json.dumps(claims).encode())
    signature = hmac.new(JWT_KEY.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{_b64(signature)}"


@dataclass
class ContextForge:
    url: str
    token: str
    calls: Path
    log: Path

    def request(self, method: str, path: str, body: object = None) -> Any:
        req = urllib.request.Request(
            self.url + path,
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as answer:
                return json.loads(answer.read() or b"null")
        except urllib.error.HTTPError as exc:
            return {"http_status": exc.code, "body": exc.read().decode(errors="replace")}

    def call(self, tool: str, arguments: dict[str, Any]) -> Any:
        return self.request(
            "POST",
            "/rpc",
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            },
        )

    def runs(self) -> list[str]:
        """The tools that really ran, as the MCP server saw them."""
        return self.calls.read_text().split() if self.calls.exists() else []


def _wait(url: str, proc: subprocess.Popen[bytes], log: Path, timeout: float = 120.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and proc.poll() is None:
        try:
            urllib.request.urlopen(url, timeout=2).read()
        except urllib.error.HTTPError:
            return
        except OSError:
            time.sleep(0.3)
        else:
            return
    raise RuntimeError(f"no answer from {url}\n{log.read_text(errors='replace')[-6000:]}")


@contextlib.contextmanager
def _process(args: list[str], env: dict[str, str], cwd: Path, log: Path) -> Iterator[Any]:
    with log.open("wb") as out:
        proc = subprocess.Popen(args, env=env, cwd=cwd, stdout=out, stderr=subprocess.STDOUT)
        try:
            yield proc
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


@contextlib.contextmanager
def contextforge(work: Path, plugins: Path, extra: dict[str, str]) -> Iterator[ContextForge]:
    """ContextForge on loopback with a SQLite database, and the test server registered."""
    work.mkdir(parents=True, exist_ok=True)
    port, mcp_port = free_port(), free_port()
    calls = work / "calls.log"
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("UNDENIA_", "COV_"))},
        "DATABASE_URL": f"sqlite:///{work / 'mcp.db'}",
        "PLUGINS_ENABLED": "true",
        "PLUGINS_CONFIG_FILE": str(plugins),
        "JWT_SECRET_KEY": JWT_KEY,
        "AUTH_ENCRYPTION_SECRET": JWT_KEY,
        "BASIC_AUTH_PASSWORD": PASSWORD,
        "PLATFORM_ADMIN_EMAIL": USER,
        "PLATFORM_ADMIN_PASSWORD": PASSWORD,
        "DEFAULT_USER_PASSWORD": PASSWORD,
        "CACHE_TYPE": "memory",
        # The test MCP server listens on loopback.
        "SSRF_ALLOW_LOCALHOST": "true",
        "SSRF_ALLOW_PRIVATE_NETWORKS": "true",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        **extra,
    }
    server = [sys.executable, str(HERE / "mcp_server.py"), str(mcp_port), str(calls)]
    gateway = [
        sys.executable,
        "-m",
        "uvicorn",
        "mcpgateway.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-level",
        "warning",
    ]
    log = work / "contextforge.log"
    with (
        _process(server, env, work, work / "mcp.log") as mcp,
        _process(gateway, env, work, log) as proc,
    ):
        _wait(f"http://127.0.0.1:{mcp_port}/", mcp, work / "mcp.log")
        url = f"http://127.0.0.1:{port}"
        _wait(f"{url}/health", proc, log)
        cf = ContextForge(url=url, token=jwt(), calls=calls, log=log)
        added = cf.request(
            "POST",
            "/gateways",
            {
                "name": "payroll",
                "url": f"http://127.0.0.1:{mcp_port}/mcp",
                "transport": "STREAMABLEHTTP",
            },
        )
        if "id" not in added:
            raise RuntimeError(f"gateway not registered: {added}\n{log.read_text()[-6000:]}")
        yield cf
