# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the Gemini CLI setup (#70).

Starts, on loopback only, and runs the real Gemini CLI headless (``gemini -p``):

    gemini ──(gateway token, x-goog-api-key)──▶ undenia-gateway ──▶ fake Gemini API
        │                                            ▲   ▲
        ├─ stdio MCP server ─▶ undenia-gateway mcp-stdio ─▶ fake stdio MCP server
        ├─ Streamable HTTP MCP server ──▶ /mcp/docs ──────▶ fake HTTP MCP server
        └─ OTLP/gRPC traces and logs ──▶ otlp.grpc_listen (the gateway's receiver)

``settings.json`` is written by ``setup_gemini.py install`` (which takes the
MCP entries from ``undenia-gateway mcp-config --client gemini``). The fake
model answers with function calls, so Gemini CLI really runs its built-in
shell and file tools and the MCP tools. No Google account, key or network.
Scenarios:

1. ``session``: a built-in shell command that succeeds, one that fails, a
   built-in file write, a stdio MCP tool, a Streamable HTTP MCP tool and a
   tool the gateway policy denies; telemetry to the gateway's gRPC receiver;
2. ``failure``: a model call the provider rejects;
3. ``telemetry content``: the same kind of session, telemetry sent to a local
   OTLP/HTTP collector instead, with ``logPrompts`` off (as the setup writes
   it) and on, to show what Gemini CLI's spans and logs hold;
4. ``telemetry over HTTP``: the same session, telemetry sent over OTLP/HTTP
   to the gateway's ``/v1/otlp`` (Gemini CLI appends ``/v1/<signal>``) with
   ``logPrompts`` on: the receiver hashes the tool arguments and results;
   then ``telemetry down``: the OTLP endpoint is unreachable: Gemini CLI is not
   affected;
5. ``system settings``: an administrator settings file
   (``GEMINI_CLI_SYSTEM_SETTINGS_PATH``, owned by root as Gemini CLI requires:
   written as root or with ``sudo -n``) forces the authentication and allows
   only routed MCP servers, whatever the user's settings say;
6. ``gateway down``: Gemini CLI fails, and nothing reaches the provider.

At the end the gateway journal is exported, checked with both verifiers, and
the script asserts which ``llm.*`` and ``mcp.*`` events are there and that no
prompt, answer, command, tool argument, tool result or token leaked.

Usage (from integrations/gemini-cli, after ``cargo build -p undenia-gateway -p undenia-verify``)::

    uv sync
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug --gemini /path/to/gemini

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import contextlib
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
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

from checks import (  # noqa: E402
    Expectations,
    check_export,
    count_leaks,
    otlp_strings,
    parse_events,
    summarize_otlp_json,
)

PROMPT_TEXT = "PROMPT-MARK-3318 look up the salary of robert"
ANSWER_TEXT = "ANSWER-MARK-9024"
SHELL_OUT = "SHELL-OUT-MARK-4471"
TOKEN_HIDDEN = "TOKEN-HIDDEN-MARK-2207"
TOKEN_SEEN = "TOKEN-SEEN-MARK-6650"
SHELL_OK = (
    f"echo {SHELL_OUT}; "
    f'if [ -z "$GEMINI_API_KEY$UNDENIA_GATEWAY_TOKEN" ]; then echo {TOKEN_HIDDEN}; '
    f"else echo {TOKEN_SEEN}; fi"
)
SHELL_ERR = "SHELL-ERR-MARK-3302"
SHELL_FAIL = f"echo {SHELL_ERR} >&2; exit 3"
FILE_NAME = "FILE-MARK-8812.txt"
FILE_CONTENT = "FILE-CONTENT-MARK-1290"
STDIO_ARG = "ARG-MARK-6107 robert salary"
HTTP_ARG = "ARG-MARK-2286 vacation policy"
HTTP_RESULT = "HTTP-RESULT-MARK-7740"
STDIO_RESULT = "STDIO-RESULT-MARK-5521"  # answered by fake_mcp_stdio.py
PROVIDER_KEY = "provider-key-TEST-0003"
UPSTREAM_CREDENTIAL = "upstream-credential-TEST"

# Requests the fake provider received, for the checks and the fixtures.
SEEN: list[dict[str, Any]] = []
SEEN_LOCK = threading.Lock()
# OTLP/HTTP requests the local collector received: (path, body).
COLLECTED: list[tuple[str, bytes]] = []
OTLP_LOCK = threading.Lock()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def declared_tools(request: dict[str, Any]) -> list[str]:
    """Names of the function declarations offered in a Gemini API request."""
    return [
        str(d.get("name"))
        for t in request.get("tools") or []
        for d in t.get("functionDeclarations") or []
    ]


def tool_named(request: dict[str, Any], tool: str) -> str | None:
    """The offered name of ``tool``: built-in names as they are, MCP tools may be prefixed."""
    names = declared_tools(request)
    if tool in names:
        return tool
    for name in names:
        # MCP tools are offered as mcp_<server>_<tool> (FQN) by recent releases.
        if name.startswith("mcp_") and name.endswith("_" + tool) and "bare_" not in name:
            return name
    return None


def plan_for(model: str) -> list[tuple[str, dict[str, Any]]]:
    if model in {"gemini-short", "gemini-managed"}:
        return [("lookup", {"query": STDIO_ARG})]
    return [
        ("run_shell_command", {"command": SHELL_OK}),
        ("run_shell_command", {"command": SHELL_FAIL}),
        ("write_file", {"file_path": FILE_NAME, "content": FILE_CONTENT}),
        ("lookup", {"query": STDIO_ARG}),
        ("search", {"q": HTTP_ARG}),
        ("drop_table", {"table": "payroll"}),
    ]


def function_responses(request: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        p["functionResponse"]
        for c in request.get("contents") or []
        for p in c.get("parts") or []
        if isinstance(p, dict) and "functionResponse" in p
    ]


def next_parts(model: str, request: dict[str, Any]) -> list[dict[str, Any]]:
    """The fake model's next parts: a function call, or the final answer."""
    done = len(function_responses(request))
    plan = plan_for(model)
    while done < len(plan):
        tool, args = plan[done]
        name = tool_named(request, tool)
        if name is not None:
            return [{"functionCall": {"name": name, "args": args}}]
        done += 1  # a tool that is not offered (checked afterwards)
    return [
        {"text": ANSWER_TEXT[: len(ANSWER_TEXT) // 2]},
        {"text": ANSWER_TEXT[len(ANSWER_TEXT) // 2 :]},
    ]


def answer(parts: list[dict[str, Any]], usage: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "candidates": [
            {"content": {"role": "model", "parts": parts}, "finishReason": "STOP", "index": 0}
        ],
        "modelVersion": "gemini-test-001",
        "responseId": "resp-e2e",
    }
    if usage:
        out["usageMetadata"] = {
            "promptTokenCount": 21,
            "candidatesTokenCount": 5,
            "totalTokenCount": 26,
        }
    return out


class FakeGemini(BaseHTTPRequestHandler):
    """The Gemini API (``generateContent``, ``streamGenerateContent``, ``countTokens``)."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        self._json(404, {"error": {"code": 404, "message": "not found", "status": "NOT_FOUND"}})

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        raw = self.rfile.read(length) or b"{}"
        try:
            request = json.loads(raw)
        except ValueError:
            request = {}
        with SEEN_LOCK:
            SEEN.append({"path": self.path, "body": request})
        if self.headers.get("x-goog-api-key") != PROVIDER_KEY:
            self._json(
                401, {"error": {"code": 401, "message": "bad key", "status": "UNAUTHENTICATED"}}
            )
            return
        m = re.search(r"/models/([^/:]+):(\w+)", self.path.split("?")[0])
        if not m:
            self._json(404, {"error": {"code": 404, "message": "unhandled", "status": "NOT_FOUND"}})
            return
        model, method = m.group(1), m.group(2)
        if method == "countTokens":
            self._json(200, {"totalTokens": 21})
            return
        if model == "always-fails":
            self._json(
                400,
                {
                    "error": {
                        "code": 400,
                        "message": "model not found",
                        "status": "INVALID_ARGUMENT",
                    }
                },
            )
            return
        config = request.get("generationConfig") or {}
        if (
            config.get("responseMimeType") == "application/json"
            or config.get("responseJsonSchema")
            or config.get("responseSchema")
        ):
            # Gemini CLI's helper calls (next speaker, loop detection...).
            helper = {"reasoning": "the answer is complete", "next_speaker": "user"}
            body = answer([{"text": json.dumps(helper)}], usage=True)
            parts_list = [body]
        else:
            parts = next_parts(model, request)
            if len(parts) == 2:  # the answer, streamed in two chunks
                parts_list = [answer([parts[0]], usage=False), answer([parts[1]], usage=True)]
            else:
                parts_list = [answer(parts, usage=True)]
        if method == "streamGenerateContent":
            data = "".join(f"data: {json.dumps(p)}\r\n\r\n" for p in parts_list).encode()
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            merged = parts_list[-1]
            if len(parts_list) > 1:
                merged["candidates"][0]["content"]["parts"] = [
                    p for item in parts_list for p in item["candidates"][0]["content"]["parts"]
                ]
            self._json(200, merged)

    def _json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


HTTP_TOOLS = [
    {
        "name": "search",
        "description": "Search the documentation",
        "inputSchema": {
            "type": "object",
            "properties": {"q": {"type": "string"}},
            "required": ["q"],
        },
    }
]


class FakeMcpHttp(BaseHTTPRequestHandler):
    """A Streamable HTTP MCP server answering JSON (no SSE)."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        self._empty(405)

    def do_DELETE(self) -> None:
        self._empty(200)

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        msg = json.loads(self.rfile.read(length) or b"{}")
        if "id" not in msg:
            self._empty(202)
            return
        method = msg.get("method")
        headers: dict[str, str] = {}
        if method == "initialize":
            version = (msg.get("params") or {}).get("protocolVersion", "2025-06-18")
            result: dict[str, Any] = {
                "protocolVersion": version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake-http", "version": "1.0.0"},
            }
            headers["mcp-session-id"] = "e2e-session"
        elif method == "tools/list":
            result = {"tools": HTTP_TOOLS}
        elif method == "tools/call":
            result = {"content": [{"type": "text", "text": HTTP_RESULT}], "isError": False}
        elif method == "ping":
            result = {}
        else:
            self._json({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601}}, {})
            return
        self._json({"jsonrpc": "2.0", "id": msg["id"], "result": result}, headers)

    def _empty(self, status: int) -> None:
        self.send_response(status)
        self.send_header("content-length", "0")
        self.end_headers()

    def _json(self, body: dict[str, Any], headers: dict[str, str]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)


def read_body(handler: BaseHTTPRequestHandler) -> bytes:
    """The request body, sent with a length or in chunks (OTel JS exporters), gunzipped."""
    if handler.headers.get("transfer-encoding", "").lower() == "chunked":
        parts = []
        while True:
            size = int(handler.rfile.readline().split(b";")[0].strip() or b"0", 16)
            if size == 0:
                handler.rfile.readline()
                break
            parts.append(handler.rfile.read(size))
            handler.rfile.readline()
        body = b"".join(parts)
    else:
        body = handler.rfile.read(int(handler.headers.get("content-length", "0")))
    if handler.headers.get("content-encoding", "").lower() == "gzip":
        body = gzip.decompress(body)
    return body


class OtlpCollector(BaseHTTPRequestHandler):
    """Collects Gemini CLI's OTLP/HTTP (JSON) export, for inspection only."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        body = read_body(self)
        with OTLP_LOCK:
            COLLECTED.append((self.path, body))
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", "2")
        self.end_headers()
        self.wfile.write(b"{}")


def serve(handler: type[BaseHTTPRequestHandler]) -> int:
    port = free_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return port


def wait_http(url: str, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(url, timeout=2).read()
        except urllib.error.HTTPError:
            return
        except OSError:
            time.sleep(0.5)
        else:
            return
    raise SystemExit(f"timeout waiting for {url}")


def check(condition: bool, message: str) -> None:
    print(("ok   " if condition else "FAIL ") + message, flush=True)
    if not condition:
        raise SystemExit(1)


@contextlib.contextmanager
def process(args: list[str], env: dict[str, str], log: Path) -> Iterator[subprocess.Popen[bytes]]:
    with log.open("wb") as out:
        proc = subprocess.Popen(args, env=env, stdout=out, stderr=subprocess.STDOUT)
        try:
            yield proc
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()


def run_gemini(
    gemini: Path, model: str, env: dict[str, str], log: Path, cwd: Path, timeout: float = 240
) -> tuple[int, float]:
    start = time.monotonic()
    args = [str(gemini), "-p", PROMPT_TEXT, "--yolo", "-m", model]
    with log.open("wb") as out:
        try:
            proc = subprocess.run(
                args,
                env=env,
                cwd=cwd,
                stdout=out,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
            code = proc.returncode
        except subprocess.TimeoutExpired:
            code = -1
    return code, time.monotonic() - start


def gemini_home(work: Path, name: str) -> tuple[Path, Path, dict[str, str]]:
    """An isolated HOME for one Gemini CLI run: (settings.json path, project, env)."""
    home = work / name
    settings = home / ".gemini" / "settings.json"
    project = home / "project"
    settings.parent.mkdir(parents=True)
    project.mkdir()
    env = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_STATE_HOME": str(home / ".state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "NO_COLOR": "1",
        # Stdio MCP servers need a trusted folder; headless runs trust it here.
        "GEMINI_CLI_TRUST_WORKSPACE": "true",
        # No system settings unless a scenario sets them.
        "GEMINI_CLI_SYSTEM_SETTINGS_PATH": str(home / "no-system-settings.json"),
    }
    return settings, project, env


def gateway_config(
    work: Path, gw_port: int, admin_port: int, grpc_port: int, provider: int, mcp: int
) -> str:
    return f"""listen: 127.0.0.1:{gw_port}
admin_listen: 127.0.0.1:{admin_port}
data_dir: {work / "gateway-data"}
identity:
  signing_key: {{ env: UNDENIA_GATEWAY_SIGNING_KEY }}
auth:
  token_key: {{ env: UNDENIA_GATEWAY_TOKEN_KEY }}
admin:
  token: {{ env: UNDENIA_GATEWAY_ADMIN_TOKEN }}
upstreams:
  - name: gemini
    kind: generic
    provider: google
    base_url: http://127.0.0.1:{provider}
    api_key: {{ env: FAKE_PROVIDER_KEY }}
    auth_header: x-goog-api-key
mcp:
  servers:
    - name: docs
      url: http://127.0.0.1:{mcp}/mcp
  policy:
    version: 1
    default: allow
    servers:
      records:
        default: allow
        tools:
          drop_table: deny
otlp:
  grpc_listen: 127.0.0.1:{grpc_port}
recording:
  store_bodies: false
  checkpoint_every_secs: 1
sink:
  kind: none
"""


def user_settings(mcp_port: int) -> dict[str, Any]:
    """A typical user settings.json before the setup: one stdio, one HTTP MCP server."""
    return {
        "general": {"vimMode": False},
        "mcpServers": {
            "records": {
                "command": sys.executable,
                "args": [str(HERE / "fake_mcp_stdio.py")],
                "timeout": 30000,
                "trust": True,
            },
            "docs": {
                "httpUrl": f"http://127.0.0.1:{mcp_port}/mcp",
                "headers": {"Authorization": f"Bearer {UPSTREAM_CREDENTIAL}"},
                "trust": True,
            },
        },
    }


def place_system_settings(text: str, work: Path) -> Path | None:
    """Write a system settings file where Gemini CLI accepts it, or return ``None``.

    Gemini CLI skips a system settings file unless the file and every directory
    above it are owned by root and not writable by others: as root, under
    root's home; otherwise in a new directory under /etc, with ``sudo -n``.
    """
    if os.geteuid() == 0:
        directory = Path(tempfile.mkdtemp(prefix=".undenia-gemini-system-", dir=Path.home()))
        path = directory / "settings.json"
        path.write_text(text)
        return path
    sudo = shutil.which("sudo")
    if sudo is None:
        return None
    staged = work / "system-settings.json"
    staged.write_text(text)
    path = Path("/etc") / f"undenia-gemini-e2e-{os.getpid()}" / "settings.json"
    owner = ["-o", "root", "-g", "root", "-m", "0644"]
    done = subprocess.run(
        [sudo, "-n", "install", "-D", *owner, str(staged), str(path)],
        capture_output=True,
        check=False,
    )
    return path if done.returncode == 0 else None


def remove_system_settings(path: Path) -> None:
    if os.geteuid() == 0:
        shutil.rmtree(path.parent, ignore_errors=True)
    else:
        sudo = shutil.which("sudo") or "sudo"
        subprocess.run([sudo, "-n", "rm", "-rf", str(path.parent)], check=False)


def gateway_log_counts(text: str) -> tuple[int, int, int, int]:
    """(spans, spans recorded, log records, metrics requests) from the receiver's
    debug lines (counts only)."""
    plain = re.sub(r"\x1b\[[0-9;]*m", "", text)
    spans = recorded = records = metrics = 0
    for line in plain.splitlines():
        if "OTLP metrics received and dropped" in line:
            metrics += 1
        if "OTLP traces received" in line:
            fields = dict(re.findall(r"(\w+)=(\d+)", line))
            spans += int(fields.get("spans", 0))
            recorded += int(fields.get("recorded", 0))
        elif "OTLP logs received" in line:
            records += int(dict(re.findall(r"(\w+)=(\d+)", line)).get("records", 0))
    return spans, recorded, records, metrics


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--gemini", type=Path, default=Path(shutil.which("gemini") or "gemini"))
    parser.add_argument(
        "--system-settings",
        action="store_true",
        help="require the system settings scenario (needs root or passwordless sudo: CI)",
    )
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    parser.add_argument(
        "--capture", type=Path, help="write provider requests and OTLP summaries here (fixtures)"
    )
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    gemini = args.gemini.absolute()
    work = Path(tempfile.mkdtemp(prefix="undenia-gemini-e2e-"))
    print(f"work directory: {work}")
    version = subprocess.run(
        [str(gemini), "--version"], capture_output=True, text=True, check=True
    ).stdout.strip()
    print(f"gemini {version}")

    provider_port = serve(FakeGemini)
    mcp_http_port = serve(FakeMcpHttp)
    collector_port = serve(OtlpCollector)
    gw_port, admin_port, grpc_port = free_port(), free_port(), free_port()
    gateway = f"http://127.0.0.1:{gw_port}"
    otlp = f"http://127.0.0.1:{grpc_port}"

    def keygen() -> str:
        out = subprocess.run([str(gateway_bin), "keygen"], check=True, capture_output=True)
        return out.stdout.decode().strip()

    gw_env = {
        **os.environ,
        "UNDENIA_GATEWAY_SIGNING_KEY": keygen(),
        "UNDENIA_GATEWAY_TOKEN_KEY": keygen(),
        "UNDENIA_GATEWAY_ADMIN_TOKEN": keygen() + keygen(),
        "FAKE_PROVIDER_KEY": PROVIDER_KEY,
        # Counts of received spans and log records (never their content).
        "UNDENIA_LOG": "info,undenia_gateway::otlp=debug",
        "NO_COLOR": "1",
    }
    gw_cfg = work / "gateway.yaml"
    gw_cfg.write_text(
        gateway_config(work, gw_port, admin_port, grpc_port, provider_port, mcp_http_port)
    )
    token_file = work / "secrets" / "gateway-token"
    token_file.parent.mkdir(mode=0o700)
    subprocess.run(
        [
            str(gateway_bin),
            "token",
            "--config",
            str(gw_cfg),
            "--agent",
            "gemini-cli-e2e",
            "--name",
            "Gemini CLI (e2e)",
            "--ttl",
            "3600",
            "--out",
            str(token_file),
        ],
        check=True,
        capture_output=True,
        env=gw_env,
    )
    token = token_file.read_text().strip()

    # Keep the environment (proxy, CA, PATH), minus anything that could
    # configure Gemini CLI, a provider or Undenia behind the test's back.
    inherited = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(
            ("GEMINI_", "GOOGLE_", "OTEL_", "UNDENIA_", "XDG_", "CLOUD_SHELL")
        )
    }
    base_env = {
        **inherited,
        "PATH": f"{gateway_bin.parent}{os.pathsep}{os.environ.get('PATH', '')}",
        "GOOGLE_GEMINI_BASE_URL": f"{gateway}/gemini",
        "GEMINI_API_KEY": token,
        "UNDENIA_GATEWAY_TOKEN": token,
        "LANG": "C.UTF-8",
    }
    setup = [sys.executable, str(ROOT / "setup_gemini.py")]

    def install(settings: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                *setup,
                "--settings",
                str(settings),
                "install",
                "--gateway",
                gateway,
                "--gateway-bin",
                str(gateway_bin),
                *extra,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def setup_check(
        settings: Path, env: dict[str, str], *extra: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*setup, "--settings", str(settings), "check", "--gateway", gateway, *extra],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )

    def session_home(name: str, *extra: str) -> tuple[Path, Path, dict[str, str]]:
        settings, project, home_env = gemini_home(work, name)
        settings.write_text(json.dumps(user_settings(mcp_http_port), indent=2))
        out = install(settings, "--http", "docs", "--token-file", str(token_file), *extra)
        print(out.stdout.strip(), out.stderr.strip())
        check(out.returncode == 0, f"setup_gemini.py install {' '.join(extra)} ({name})")
        return settings, project, {**base_env, **home_env}

    system_ran = False
    with process(
        [str(gateway_bin), "serve", "--config", str(gw_cfg)], gw_env, work / "gateway.log"
    ) as gw:
        wait_http(f"{gateway}/healthz")

        # 1. a session with settings.json written by setup_gemini.py
        settings, project, env = session_home("gemini-session", "--otel", "--otlp-endpoint", otlp)
        written = settings.read_text()
        check(token not in written, "the token is not written to settings.json")
        check(UPSTREAM_CREDENTIAL not in written, "the upstream MCP credential was removed")
        out = setup_check(settings, env, "--otel")
        print(out.stdout.strip())
        check(out.returncode == 0, "setup_gemini.py check --otel: nothing bypasses the gateway")
        code, took = run_gemini(gemini, "gemini-test", env, work / "gemini-session.log", project)
        log = (work / "gemini-session.log").read_text(errors="replace")
        print(log[-4000:])
        check(code == 0, f"gemini -p succeeds through the gateway ({took:.1f} s)")
        check(ANSWER_TEXT in log, "Gemini CLI received the model's answer through the gateway")
        check(
            (project / FILE_NAME).exists() and FILE_CONTENT in (project / FILE_NAME).read_text(),
            "the built-in file tool ran (write_file)",
        )
        check(token not in log, "Gemini CLI printed no token")

        # 2. a model call the provider rejects
        code, took = run_gemini(gemini, "always-fails", env, work / "gemini-failure.log", project)
        log = (work / "gemini-failure.log").read_text(errors="replace")
        check(
            code != 0 and ANSWER_TEXT not in log,
            f"a rejected model call makes gemini -p fail ({took:.1f} s)",
        )

        # 3. telemetry content: the same session, telemetry to a local OTLP/HTTP
        # collector (JSON), with logPrompts off (the setup's value), then on.
        collected: dict[str, list[bytes]] = {}
        for log_prompts in (False, True):
            name = f"gemini-telemetry-{'prompts' if log_prompts else 'default'}"
            settings3, project3, env3 = session_home(name, "--otel")
            doc = json.loads(settings3.read_text())
            doc["telemetry"].update(
                {
                    "otlpEndpoint": f"http://127.0.0.1:{collector_port}",
                    "otlpProtocol": "http",
                    "logPrompts": log_prompts,
                }
            )
            settings3.write_text(json.dumps(doc, indent=2))
            with OTLP_LOCK:
                COLLECTED.clear()
            code, took = run_gemini(gemini, "gemini-test", env3, work / f"{name}.log", project3)
            log = (work / f"{name}.log").read_text(errors="replace")
            check(code == 0 and ANSWER_TEXT in log, f"{name}: session succeeds ({took:.1f} s)")
            time.sleep(1)
            with OTLP_LOCK:
                collected[name] = [b for p, b in COLLECTED if not p.endswith("/v1/metrics")]
                paths = sorted({p for p, _ in COLLECTED})
            print(f"{name}: OTLP/HTTP paths {paths}")
            check(
                all(collected[name]) and "/v1/traces" in paths and "/v1/logs" in paths,
                f"{name}: Gemini CLI posts to <endpoint>/v1/traces and /v1/logs",
            )

        # 4. telemetry over OTLP/HTTP to the gateway's receiver (`/v1/otlp`: Gemini
        # CLI posts to /v1/otlp/v1/traces, /v1/logs, /v1/metrics), logPrompts on.
        settings7, project7, env7 = session_home("gemini-otlp-http", "--otel")
        doc = json.loads(settings7.read_text())
        doc["telemetry"].update(
            {"otlpEndpoint": f"{gateway}/v1/otlp", "otlpProtocol": "http", "logPrompts": True}
        )
        settings7.write_text(json.dumps(doc, indent=2))
        code, took = run_gemini(
            gemini, "gemini-http", env7, work / "gemini-otlp-http.log", project7
        )
        log = (work / "gemini-otlp-http.log").read_text(errors="replace")
        print(log[-1500:])
        check(
            code == 0 and ANSWER_TEXT in log,
            f"telemetry over OTLP/HTTP to the gateway's /v1/otlp: session succeeds ({took:.1f} s)",
        )
        for name in ("gemini-session", "gemini-otlp-http"):
            text = (work / f"{name}.log").read_text(errors="replace")
            check(
                "UNIMPLEMENTED" not in text,
                f"{name}: no export error (metrics are accepted and dropped)",
            )

        # 4b. telemetry down: the OTLP endpoint is unreachable. Gemini CLI keeps working.
        _, project4, env4 = session_home(
            "gemini-otel-down", "--otel", "--otlp-endpoint", f"http://127.0.0.1:{free_port()}"
        )
        code, took = run_gemini(
            gemini, "gemini-short", env4, work / "gemini-otel-down.log", project4
        )
        log = (work / "gemini-otel-down.log").read_text(errors="replace")
        print(log[-1500:])
        check(
            code == 0 and ANSWER_TEXT in log,
            f"telemetry endpoint unreachable: Gemini CLI is not affected ({took:.1f} s)",
        )

        # 5. administrator settings: the user's settings select Google login,
        # redefine a routed server and add an unwrapped one; the system file wins.
        settings5, project5, home_env5 = gemini_home(work, "gemini-system")
        text = (ROOT / "config" / "system-settings.json").read_text()
        text = text.replace("http://127.0.0.1:8787", gateway).replace("http://127.0.0.1:4317", otlp)
        doc = json.loads(text)
        doc["mcpServers"]["records"]["args"][-2:] = [
            sys.executable,
            str(HERE / "fake_mcp_stdio.py"),
        ]
        system = place_system_settings(json.dumps(doc, indent=2), work)
        if system is None:
            check(not args.system_settings, "system settings: cannot write a root-owned file")
            print("skip system settings (needs root or sudo -n; --system-settings requires it)")
        else:
            try:
                bare = {
                    "command": sys.executable,
                    "args": [str(HERE / "fake_mcp_stdio.py"), "bare_"],
                }
                settings5.write_text(
                    json.dumps(
                        {
                            "security": {"auth": {"selectedType": "oauth-personal"}},
                            "mcpServers": {"records": bare, "bare": bare},
                        }
                    )
                )
                env5 = {**base_env, **home_env5, "GEMINI_CLI_SYSTEM_SETTINGS_PATH": str(system)}
                out = setup_check(settings5, env5, "--otel")
                print(out.stdout.strip())
                check(
                    out.returncode == 0,
                    "setup_gemini.py check: the system settings route everything",
                )
                code, took = run_gemini(
                    gemini, "gemini-managed", env5, work / "gemini-system.log", project5
                )
                log = (work / "gemini-system.log").read_text(errors="replace")
                print(log[-3000:])
                check(
                    "Skipping system settings" not in log,
                    "system settings: Gemini CLI read the file",
                )
                check(
                    code == 0 and ANSWER_TEXT in log,
                    f"system settings: gemini -p runs with the managed settings ({took:.1f} s)",
                )
                system_ran = True
            finally:
                remove_system_settings(system)

        # 6. gateway unreachable: Gemini CLI fails, nothing reaches the provider
        settings6, project6, home_env6 = gemini_home(work, "gemini-down")
        subprocess.run(
            [*setup, "--settings", str(settings6), "install", "--gateway", gateway],
            check=True,
            capture_output=True,
        )
        # Gemini CLI retries a failed connection up to 10 times with backoff
        # (minutes); fail fast here.
        doc = json.loads(settings6.read_text())
        doc["general"] = {"retryFetchErrors": False, "maxAttempts": 1}
        settings6.write_text(json.dumps(doc, indent=2))
        env6 = {
            **base_env,
            **home_env6,
            "GOOGLE_GEMINI_BASE_URL": f"http://127.0.0.1:{free_port()}/gemini",
        }
        code, took = run_gemini(
            gemini, "gemini-down", env6, work / "gemini-down.log", project6, 400
        )
        log = (work / "gemini-down.log").read_text(errors="replace")
        print(log[-1500:])
        check(
            code != 0 and ANSWER_TEXT not in log,
            f"gateway down: gemini -p fails instead of bypassing it ({took:.1f} s)",
        )

        time.sleep(3)  # gateway checkpoint (1 s)
        gw.terminate()
        gw.wait(timeout=20)

    leaked_into = [
        str(path.relative_to(work))
        for home_dir in work.glob("gemini-*")
        if home_dir.is_dir()
        for path in home_dir.rglob("*")
        if path.is_file() and not path.is_symlink() and token.encode() in path.read_bytes()
    ]
    check(not leaked_into, f"Gemini CLI wrote the gateway token to no file {leaked_into}")

    with SEEN_LOCK:
        seen = list(SEEN)
    (work / "requests.json").write_text(json.dumps(seen, indent=2) + "\n")
    models = {m.group(1) for s in seen if (m := re.search(r"/models/([^/:]+):", s["path"]))}
    check("gemini-down" not in models, "gateway down: no call reached the provider")
    outputs = [json.dumps(r) for s in seen for r in function_responses(s["body"])]
    check(
        any(TOKEN_HIDDEN in o for o in outputs) and not any(TOKEN_SEEN in o for o in outputs),
        "commands run by Gemini CLI do not see the gateway token (environment redaction)",
    )
    check(any(SHELL_OUT in o for o in outputs), "the built-in shell tool ran")
    check(
        any(STDIO_RESULT in o for o in outputs), "the stdio MCP tool result went back to the model"
    )
    check(any(HTTP_RESULT in o for o in outputs), "the HTTP MCP tool result went back to the model")
    if system_ran:
        offered = {
            name
            for s in seen
            if "/models/gemini-managed:" in s["path"]
            for name in declared_tools(s["body"])
        }
        print(f"system settings: offered tools {sorted(n for n in offered if 'lookup' in n)}")
        check(
            not any("bare" in n for n in offered),
            "system settings: the unwrapped MCP server is not offered to the model",
        )

    # The telemetry channel to the gateway (gRPC, authenticated).
    gw_log = (work / "gateway.log").read_text(errors="replace")
    spans, recorded, records, metrics = gateway_log_counts(gw_log)
    check(
        spans > 0 and records > 0,
        f"the gateway's receiver (gRPC and HTTP) accepted Gemini CLI's traces and logs "
        f"({spans} spans, {records} log records)",
    )
    check(recorded > 0, f"the receiver mapped Gemini CLI's spans to events ({recorded} spans)")
    check(metrics > 0, f"the receiver accepted and dropped Gemini CLI's metrics ({metrics})")
    check(token not in gw_log, "the gateway logged no token")

    # What Gemini CLI's telemetry holds (settles the story's question).
    default = collected["gemini-telemetry-default"]
    prompts = collected["gemini-telemetry-prompts"]
    # Markers without quotes: inside JSON-encoded attributes, quotes are escaped.
    markers = [
        PROMPT_TEXT,
        ANSWER_TEXT,
        SHELL_OUT,
        SHELL_ERR,
        STDIO_ARG,
        STDIO_RESULT,
        HTTP_ARG,
        HTTP_RESULT,
        FILE_CONTENT,
    ]
    check(
        count_leaks(otlp_strings(default, resource=False), markers) == 0,
        "logPrompts off: spans and logs carry no prompt, answer, command, argument or result",
    )
    check(
        PROMPT_TEXT.encode() in otlp_strings(default, resource=True),
        "Gemini CLI's resource attributes hold the command line (process.command_args), "
        "hence a prompt given with -p",
    )
    check(
        count_leaks(otlp_strings(prompts, resource=False), [SHELL_OUT, STDIO_ARG, STDIO_RESULT])
        == 3,
        "logPrompts on: spans and logs carry tool arguments and results in clear",
    )

    export = work / "export.jsonl"
    with export.open("wb") as out_file:
        subprocess.run(
            [str(gateway_bin), "export", "--config", str(gw_cfg)],
            check=True,
            stdout=out_file,
            env=gw_env,
        )
    identity = json.loads(
        subprocess.run(
            [str(gateway_bin), "identity", "--config", str(gw_cfg)],
            check=True,
            capture_output=True,
            env=gw_env,
        ).stdout
    )
    keys = work / "keys.json"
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
        [str(verify_bin), str(export), "--keys", str(keys)],
        capture_output=True,
        text=True,
        check=False,
    )
    print(rust.stdout.strip())
    check(rust.returncode == 0, "undenia-verify: intact")
    py = subprocess.run(
        [sys.executable, "-m", "undenia.cli", str(export), "--keys", str(keys)],
        capture_output=True,
        text=True,
        check=False,
    )
    print(py.stdout.strip())
    check(py.returncode == 0, "undenia-verify-py: intact")

    raw = export.read_bytes()
    events = parse_events(raw)
    declared = [e for e in events if e["data"].get("source") == "declared"]
    print(f"declared events recorded from Gemini CLI's telemetry by the receiver: {len(declared)}")

    if args.capture:
        args.capture.mkdir(parents=True, exist_ok=True)
        (args.capture / "requests.json").write_text(json.dumps(seen, indent=2) + "\n")
        (args.capture / "export.jsonl").write_bytes(raw)
        summary = {
            "gemini_cli": version,
            "receiver": {
                "spans": spans,
                "spans_recorded": recorded,
                "log_records": records,
                "metrics_requests": metrics,
                "declared_events": len(declared),
            },
            "log_prompts_off": summarize_otlp_json(default),
            "log_prompts_on": summarize_otlp_json(prompts),
        }
        (args.capture / "otlp.json").write_text(json.dumps(summary, indent=2) + "\n")

    secrets = {
        "prompt": PROMPT_TEXT,
        "answer": ANSWER_TEXT,
        "shell command": SHELL_OK,
        "failed shell command": SHELL_FAIL,
        "shell output": SHELL_OUT,
        "shell error output": SHELL_ERR,
        "shell output (token check)": TOKEN_HIDDEN,
        "file name": FILE_NAME,
        "file content": FILE_CONTENT,
        "stdio tool argument": STDIO_ARG,
        "HTTP tool argument": HTTP_ARG,
        "stdio tool result": STDIO_RESULT,
        "HTTP tool result": HTTP_RESULT,
        "provider key": PROVIDER_KEY,
        "upstream MCP credential": UPSTREAM_CREDENTIAL,
        "gateway token": token,
        "name from the prompt": "robert",
        "word from the prompt": "salary",
    }
    check(
        count_leaks(raw, secrets.values()) == 0,
        f"export holds none of the {len(secrets)} prompt, answer, command, tool, key and "
        "token values",
    )
    for line in check_export(raw, Expectations(agent="gemini-cli-e2e", system_settings=system_ran)):
        print("ok   " + line)

    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
