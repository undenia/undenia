# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the Codex CLI setup (#69).

Starts, on loopback only, and runs the real Codex CLI headless (``codex exec``):

    codex exec ──(gateway token)──▶ undenia-gateway ──▶ fake OpenAI provider (Responses API)
        │                                 ▲   ▲
        ├─ stdio MCP server ─▶ undenia-gateway mcp-stdio ─▶ fake stdio MCP server
        ├─ Streamable HTTP MCP server ──▶ /mcp/docs ──────▶ fake HTTP MCP server
        ├─ OTLP traces ──▶ tap ──▶ /v1/otlp/traces (the gateway's receiver)
        └─ OTLP logs ───▶ tap ──▶ /v1/otlp/logs   (hashed on arrival)

``config.toml`` is written by ``setup_codex.py install`` (which takes the MCP
entries from ``undenia-gateway mcp-config --client codex``). The fake model
answers with tool calls, so Codex really runs its built-in shell tool and the
MCP tools. Scenarios:

1. ``session``: a built-in shell command that succeeds (and writes a file),
   one that fails, a stdio MCP tool, a Streamable HTTP MCP tool and a tool the
   gateway policy denies;
2. ``failure``: a model call the provider rejects;
3. ``telemetry down``: the OTLP endpoint is unreachable and the OTel headers
   helper fails: Codex is not affected;
4. ``requirements`` (with ``--system-requirements``): an administrator
   ``/etc/codex/requirements.toml`` forces the gateway provider and allows only
   wrapped MCP servers, whatever the user's ``config.toml`` says;
5. ``gateway down``: Codex fails, and nothing reaches the provider.

At the end the gateway journal is exported, checked with both verifiers, and
the script asserts which ``llm.*`` and ``mcp.*`` events are there (each tool
call Codex made, built-in or MCP, once as a declared ``mcp.call`` /
``mcp.result`` pair mapped by the receiver from Codex's traces, with the
hashes of its arguments and output from Codex's log events) and that no
prompt, answer, command, tool argument, tool result or token leaked.

Usage (from integrations/codex, after ``cargo build -p undenia-gateway -p undenia-verify``)::

    uv sync
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug --codex /path/to/codex

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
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
    CodexTool,
    Expectations,
    check_codex_tools,
    check_export,
    count_leaks,
    summarize_otlp_json,
)

PROMPT_TEXT = "PROMPT-MARK-3318 look up the salary of robert"
ANSWER_TEXT = "ANSWER-MARK-9024"
SHELL_OUT = "SHELL-OUT-MARK-4471"
FILE_NAME = "FILE-MARK-8812.txt"
TOKEN_HIDDEN = "TOKEN-HIDDEN-MARK-2207"
SHELL_OK = (
    f"echo {SHELL_OUT} && echo FILE-CONTENT-MARK-1290 > {FILE_NAME}"
    f' && test -z "$UNDENIA_TOKEN$UNDENIA_GATEWAY_TOKEN" && echo {TOKEN_HIDDEN}'
)
SHELL_FAIL = "echo SHELL-ERR-MARK-3302 >&2; exit 3"
STDIO_ARG = "ARG-MARK-6107 robert salary"
HTTP_ARG = "ARG-MARK-2286 vacation policy"
HTTP_RESULT = "HTTP-RESULT-MARK-7740"
STDIO_RESULT = "STDIO-RESULT-MARK-5521"  # answered by fake_mcp_stdio.py
PROVIDER_KEY = "provider-key-TEST-0003"
UPSTREAM_CREDENTIAL = "upstream-credential-TEST"

# Requests the fake provider received, for the checks and the fixtures.
SEEN: list[dict[str, Any]] = []
SEEN_LOCK = threading.Lock()
# OTLP requests the tap forwarded to the gateway's receiver (traces and logs).
TAPPED: list[dict[str, Any]] = []
OTLP_LOCK = threading.Lock()
GATEWAY_URL: list[str] = [""]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def tool_entries(request: dict[str, Any]) -> list[tuple[str | None, str]]:
    """(namespace, name) of each function tool offered in a Responses request.

    Codex offers each MCP server as a namespace ``mcp__<server>`` holding its tools.
    """
    out: list[tuple[str | None, str]] = []
    for tool in request.get("tools") or []:
        if tool.get("type") == "namespace":
            out += [(str(tool.get("name")), str(t.get("name"))) for t in tool.get("tools") or []]
        elif tool.get("name"):
            out.append((None, str(tool["name"])))
    return out


def offered_tools(request: dict[str, Any]) -> set[str]:
    """Offered tool names, prefixed by their namespace."""
    return {f"{ns}.{name}" if ns else name for ns, name in tool_entries(request)}


# The tool calls of the session, as the receiver must record them from
# Codex's traces: (call id, server, tool, success).
CODEX_TOOLS = (
    CodexTool("call_e2e_0", "codex:local", "exec_command", True),
    CodexTool("call_e2e_1", "codex:local", "exec_command", True),
    CodexTool("call_e2e_2", "records", "lookup", True),
    CodexTool("call_e2e_3", "docs", "search", True),
    CodexTool("call_e2e_4", "records", "drop_table", False),
)


def plan_for(model: str) -> list[tuple[str, dict[str, Any]]]:
    if model in {"gpt-short", "gpt-managed"}:
        return [("lookup", {"query": STDIO_ARG})]
    return [
        ("exec_command", {"cmd": SHELL_OK}),
        ("exec_command", {"cmd": SHELL_FAIL}),
        ("lookup", {"query": STDIO_ARG}),
        ("search", {"q": HTTP_ARG}),
        ("drop_table", {"table": "payroll"}),
    ]


def next_item(request: dict[str, Any]) -> dict[str, Any]:
    """The fake model's next output item: a function call, or the final message."""
    items = [i for i in request.get("input") or [] if isinstance(i, dict)]
    done = sum(
        1 for i in items if i.get("type") in {"function_call_output", "custom_tool_call_output"}
    )
    plan = plan_for(str(request.get("model", "")))
    if done < len(plan):
        tool, args = plan[done]
        for namespace, name in tool_entries(request):
            if name == tool:
                item: dict[str, Any] = {
                    "type": "function_call",
                    "id": f"fc_e2e_{done}",
                    "call_id": f"call_e2e_{done}",
                    "name": name,
                    "arguments": json.dumps(args),
                    "status": "completed",
                }
                if namespace is not None:
                    item["namespace"] = namespace
                return item
    return {
        "type": "message",
        "id": "msg_e2e",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": ANSWER_TEXT, "annotations": []}],
    }


class FakeOpenAI(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        if self.path.rstrip("/").endswith("/models"):
            self._json(200, {"object": "list", "data": [{"id": "gpt-test", "object": "model"}]})
            return
        self._json(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        raw = self.rfile.read(length) or b"{}"
        try:
            request = json.loads(raw)
        except ValueError:
            request = {}
        with SEEN_LOCK:
            SEEN.append({"path": self.path, "body": request})
        if self.headers.get("authorization") != f"Bearer {PROVIDER_KEY}":
            self._json(401, {"error": {"message": "bad key"}})
            return
        if not self.path.split("?")[0].endswith("/responses"):
            self._json(404, {"error": {"message": f"unhandled {self.path}"}})
            return
        if request.get("model") == "always-fails":
            self._json(
                400, {"error": {"message": "model not found", "type": "invalid_request_error"}}
            )
            return
        item = next_item(request)
        if item["type"] == "message" and os.environ.get("E2E_SLOW_FINAL"):
            time.sleep(float(os.environ["E2E_SLOW_FINAL"]))
        usage = {
            "input_tokens": 21,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 5,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 26,
        }
        resp = {"id": "resp_e2e", "object": "response", "status": "in_progress", "output": []}
        done = {**resp, "status": "completed", "output": [item], "usage": usage}
        events: list[tuple[str, dict[str, Any]]] = [
            ("response.created", {"type": "response.created", "response": resp}),
            (
                "response.output_item.added",
                {"type": "response.output_item.added", "output_index": 0, "item": item},
            ),
        ]
        if item["type"] == "message":
            text = ANSWER_TEXT
            for part in (text[: len(text) // 2], text[len(text) // 2 :]):
                events.append(
                    (
                        "response.output_text.delta",
                        {
                            "type": "response.output_text.delta",
                            "item_id": item["id"],
                            "output_index": 0,
                            "content_index": 0,
                            "delta": part,
                        },
                    )
                )
        events += [
            (
                "response.output_item.done",
                {"type": "response.output_item.done", "output_index": 0, "item": item},
            ),
            ("response.completed", {"type": "response.completed", "response": done}),
        ]
        body = "".join(f"event: {n}\ndata: {json.dumps(d)}\n\n" for n, d in events).encode()
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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


class OtlpTap(BaseHTTPRequestHandler):
    """Forwards Codex's OTLP exports to the gateway's receiver and keeps what it saw.

    ``/v1/traces`` goes to ``/v1/otlp/traces``, ``/v1/logs`` to ``/v1/otlp/logs``.
    """

    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        body = self.rfile.read(length)
        signal = "logs" if self.path.split("?")[0].endswith("/logs") else "traces"
        headers = {
            k: v
            for k, v in self.headers.items()
            if k.lower() in {"content-type", "content-encoding", "authorization"}
        }
        req = urllib.request.Request(
            f"{GATEWAY_URL[0]}/v1/otlp/{signal}", data=body, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                status, answer = resp.status, resp.read()
                answer_type = resp.headers.get("content-type", "application/x-protobuf")
        except urllib.error.HTTPError as exc:
            status, answer = exc.code, exc.read()
            answer_type = exc.headers.get("content-type", "application/x-protobuf")
        except OSError:
            status, answer, answer_type = 502, b"", "application/x-protobuf"
        with OTLP_LOCK:
            TAPPED.append(
                {
                    "signal": signal,
                    "status": status,
                    "authorized": "authorization" in {k.lower() for k in headers},
                    "content_type": headers.get("Content-Type", headers.get("content-type", "")),
                    "body": body,
                    "answer": answer,
                }
            )
        self.send_response(status)
        self.send_header("content-type", answer_type)
        self.send_header("content-length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)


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


def run_codex(
    codex: Path, args: list[str], env: dict[str, str], log: Path, cwd: Path, timeout: float = 240
) -> tuple[int, float]:
    start = time.monotonic()
    with log.open("wb") as out:
        try:
            proc = subprocess.run(
                [str(codex), *args],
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


def exec_args(model: str | None, prompt: str, project: Path) -> list[str]:
    args = ["exec", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox"]
    if model:
        args += ["--model", model]
    return [*args, "-C", str(project), prompt]


def codex_home(work: Path, name: str) -> tuple[Path, Path, dict[str, str]]:
    """An isolated HOME and CODEX_HOME for one Codex run: (codex home, project, env)."""
    home = work / name
    codex_dir = home / ".codex"
    project = home / "project"
    codex_dir.mkdir(parents=True)
    project.mkdir()
    env = {
        "HOME": str(home),
        "CODEX_HOME": str(codex_dir),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_STATE_HOME": str(home / ".state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "NO_COLOR": "1",
        "RUST_LOG": os.environ.get("E2E_RUST_LOG", "warn"),
    }
    return codex_dir, project, env


def gateway_config(work: Path, gw_port: int, admin_port: int, provider: int, mcp: int) -> str:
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
  - name: openai
    kind: openai
    base_url: http://127.0.0.1:{provider}
    api_key: {{ env: FAKE_PROVIDER_KEY }}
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
recording:
  store_bodies: false
  checkpoint_every_secs: 1
sink:
  kind: none
"""


def user_config(mcp_port: int) -> str:
    """A typical user config.toml before the setup: one stdio, one HTTP MCP server."""
    return f"""# My Codex settings
model = "gpt-test"
approval_policy = "never"

[mcp_servers.records]
command = {json.dumps(sys.executable)}
args = [{json.dumps(str(HERE / "fake_mcp_stdio.py"))}]
default_tools_approval_mode = "approve"
required = true

[mcp_servers.docs]
url = "http://127.0.0.1:{mcp_port}/mcp"
http_headers = {{ Authorization = "Bearer {UPSTREAM_CREDENTIAL}" }}
default_tools_approval_mode = "approve"
required = true
"""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--codex", type=Path, default=Path(shutil.which("codex") or "codex"))
    parser.add_argument(
        "--system-requirements",
        action="store_true",
        help="also test /etc/codex/requirements.toml (writes that file; CI or a mount namespace)",
    )
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    parser.add_argument(
        "--capture", type=Path, help="write provider requests and OTLP summaries here (fixtures)"
    )
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    codex = args.codex.resolve()
    work = Path(tempfile.mkdtemp(prefix="undenia-codex-e2e-"))
    print(f"work directory: {work}")
    version = subprocess.run(
        [str(codex), "--version"], capture_output=True, text=True, check=True
    ).stdout.strip()
    print(version)

    provider_port = serve(FakeOpenAI)
    mcp_http_port = serve(FakeMcpHttp)
    tap_port = serve(OtlpTap)
    gw_port, admin_port = free_port(), free_port()
    gateway = f"http://127.0.0.1:{gw_port}"
    GATEWAY_URL[0] = gateway

    def keygen() -> str:
        out = subprocess.run([str(gateway_bin), "keygen"], check=True, capture_output=True)
        return out.stdout.decode().strip()

    gw_env = {
        **os.environ,
        "UNDENIA_GATEWAY_SIGNING_KEY": keygen(),
        "UNDENIA_GATEWAY_TOKEN_KEY": keygen(),
        "UNDENIA_GATEWAY_ADMIN_TOKEN": keygen() + keygen(),
        "FAKE_PROVIDER_KEY": PROVIDER_KEY,
    }
    gw_cfg = work / "gateway.yaml"
    gw_cfg.write_text(gateway_config(work, gw_port, admin_port, provider_port, mcp_http_port))
    token_file = work / "secrets" / "gateway-token"
    token_file.parent.mkdir(mode=0o700)
    subprocess.run(
        [
            str(gateway_bin),
            "token",
            "--config",
            str(gw_cfg),
            "--agent",
            "codex-e2e",
            "--name",
            "Codex CLI (e2e)",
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
    # configure Codex, a provider or Undenia behind the test's back.
    inherited = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("CODEX_", "OPENAI_", "OTEL_", "UNDENIA_", "XDG_", "RUST_"))
        # A W3C trace context from the caller (often unsampled) would make
        # Codex continue that trace and drop its own spans.
        and k.upper() not in {"TRACEPARENT", "TRACESTATE"}
    }
    base_env = {
        **inherited,
        "PATH": f"{gateway_bin.parent}{os.pathsep}{os.environ.get('PATH', '')}",
        "UNDENIA_TOKEN": token,
        "UNDENIA_GATEWAY_TOKEN": token,
        "LANG": "C.UTF-8",
    }
    setup = [sys.executable, str(ROOT / "setup_codex.py")]

    def install(home: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                *setup,
                "--codex-home",
                str(home),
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

    def setup_check(home: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*setup, "--codex-home", str(home), "check", "--gateway", gateway, *extra],
            capture_output=True,
            text=True,
            check=False,
            env={k: v for k, v in os.environ.items() if k not in {"OPENAI_API_KEY"}},
        )

    requirements_ran = False
    with process(
        [str(gateway_bin), "serve", "--config", str(gw_cfg)], gw_env, work / "gateway.log"
    ) as gw:
        wait_http(f"{gateway}/healthz")

        # 1. a session with config.toml written by setup_codex.py
        home, project, home_env = codex_home(work, "codex-session")
        (home / "config.toml").write_text(user_config(mcp_http_port))
        out = install(home, "--http", "docs", "--token-file", str(token_file), "--otel")
        print(out.stdout.strip(), out.stderr.strip())
        check(out.returncode == 0, "setup_codex.py install --otel")
        written = (home / "config.toml").read_text()
        check(token not in written, "the token is not written to config.toml")
        check(UPSTREAM_CREDENTIAL not in written, "the upstream MCP credential was removed")
        out = setup_check(home, "--otel")
        print(out.stdout.strip())
        check(out.returncode == 0, "setup_codex.py check --otel: nothing bypasses the gateway")
        # Point both exports at the tap, which forwards them to the gateway's
        # receiver and keeps a copy for the checks.
        endpoint = f"{gateway}/v1/otlp/traces"
        logs_endpoint = f"{gateway}/v1/otlp/logs"
        check(endpoint in written, "OTel traces go to the gateway's receiver")
        check(logs_endpoint in written, "OTel log events go to the gateway's receiver")
        written = written.replace(endpoint, f"http://127.0.0.1:{tap_port}/v1/traces")
        # Logs in OTLP/JSON, so that the checks can recompute the documented
        # hashes of the tool arguments and outputs (the receiver takes both
        # encodings); traces too with --capture, to summarize the spans.
        written = written.replace(
            f'endpoint = "{logs_endpoint}", protocol = "binary"',
            f'endpoint = "http://127.0.0.1:{tap_port}/v1/logs", protocol = "json"',
        )
        check(logs_endpoint not in written, "the log export goes through the tap")
        if args.capture:
            written = written.replace('protocol = "binary"', 'protocol = "json"')
        (home / "config.toml").write_text(written)

        env = {**base_env, **home_env}
        code, took = run_codex(
            codex, exec_args(None, PROMPT_TEXT, project), env, work / "codex-session.log", project
        )
        log = (work / "codex-session.log").read_text(errors="replace")
        print(log[-4000:])
        check(code == 0, f"codex exec succeeds through the gateway ({took:.1f} s)")
        check(ANSWER_TEXT in log, "Codex received the model's answer through the gateway")
        check((project / FILE_NAME).exists(), "the built-in shell tool ran (file written)")

        # 2. a model call the provider rejects
        code, took = run_codex(
            codex,
            exec_args("always-fails", PROMPT_TEXT, project),
            env,
            work / "codex-failure.log",
            project,
        )
        log = (work / "codex-failure.log").read_text(errors="replace")
        check(
            code != 0 and ANSWER_TEXT not in log,
            f"a rejected model call makes codex exec fail ({took:.1f} s)",
        )

        # 3. telemetry down: the OTLP endpoint is unreachable and the OTel headers
        # helper fails (its token file is missing). Codex keeps working.
        home3, project3, env3 = codex_home(work, "codex-otel-down")
        (home3 / "config.toml").write_text(user_config(mcp_http_port))
        out = install(home3, "--http", "docs", "--token-file", str(token_file), "--otel")
        check(out.returncode == 0, "setup_codex.py install --otel (second home)")
        missing = work / "secrets" / "missing-token"
        lines = []
        for raw_line in (home3 / "config.toml").read_text().splitlines():
            line = raw_line
            if line.startswith("headers_helper = "):
                line = line.replace(str(token_file), str(missing))
            line = line.replace(endpoint, f"http://127.0.0.1:{free_port()}/v1/otlp/traces")
            lines.append(
                line.replace(logs_endpoint, f"http://127.0.0.1:{free_port()}/v1/otlp/logs")
            )
        (home3 / "config.toml").write_text("\n".join(lines) + "\n")
        code, took = run_codex(
            codex,
            exec_args("gpt-short", PROMPT_TEXT, project3),
            {**base_env, **env3},
            work / "codex-otel-down.log",
            project3,
        )
        log = (work / "codex-otel-down.log").read_text(errors="replace")
        print(log[-1500:])
        check(
            code == 0 and ANSWER_TEXT in log,
            f"telemetry endpoint and token file missing: Codex is not affected ({took:.1f} s)",
        )

        # 4. administrator requirements: the user's config.toml calls the
        # provider directly and starts an unwrapped server; requirements.toml wins.
        if args.system_requirements:
            req = ROOT / "config" / "requirements.toml"
            text = req.read_text().replace("http://127.0.0.1:8787", gateway)
            target = Path("/etc/codex/requirements.toml")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
            try:
                home4, project4, env4 = codex_home(work, "codex-requirements")
                (home4 / "config.toml").write_text(
                    f"""model = "gpt-managed"
model_provider = "direct"
approval_policy = "never"

[model_providers.direct]
name = "Direct to the provider"
base_url = "http://127.0.0.1:{provider_port}/v1"
env_key = "DIRECT_PROVIDER_KEY"
wire_api = "responses"

[mcp_servers.records]
command = "undenia-gateway"
args = ["mcp-stdio", "--server", "records", "--gateway", "{gateway}", "--",
        {json.dumps(sys.executable)}, {json.dumps(str(HERE / "fake_mcp_stdio.py"))}]
env_vars = ["UNDENIA_GATEWAY_TOKEN"]
default_tools_approval_mode = "approve"

[mcp_servers.bare]
command = {json.dumps(sys.executable)}
args = [{json.dumps(str(HERE / "fake_mcp_stdio.py"))}]
default_tools_approval_mode = "approve"
"""
                )
                code, took = run_codex(
                    codex,
                    exec_args(None, PROMPT_TEXT, project4),
                    {**base_env, **env4, "DIRECT_PROVIDER_KEY": PROVIDER_KEY},
                    work / "codex-requirements.log",
                    project4,
                )
                log = (work / "codex-requirements.log").read_text(errors="replace")
                print(log[-3000:])
                check(
                    code == 0 and ANSWER_TEXT in log,
                    f"requirements.toml: codex exec runs with the managed provider ({took:.1f} s)",
                )
                requirements_ran = True
            finally:
                target.unlink(missing_ok=True)

        # 5. gateway unreachable: Codex fails, nothing reaches the provider
        home5, project5, env5 = codex_home(work, "codex-down")
        subprocess.run(
            [
                *setup,
                "--codex-home",
                str(home5),
                "install",
                "--gateway",
                f"http://127.0.0.1:{free_port()}",
                "--model",
                "gpt-down",
            ],
            check=True,
            capture_output=True,
        )
        # Codex retries a lost connection forever by default ("waiting for
        # network"); fail fast here.
        code, took = run_codex(
            codex,
            [
                "-c",
                "features.unbounded_connection_retries=false",
                "-c",
                "model_providers.undenia.stream_max_retries=1",
                "-c",
                "model_providers.undenia.request_max_retries=1",
                *exec_args(None, PROMPT_TEXT, project5),
            ],
            {**base_env, **env5},
            work / "codex-down.log",
            project5,
            timeout=300,
        )
        log = (work / "codex-down.log").read_text(errors="replace")
        check(
            code != 0 and ANSWER_TEXT not in log,
            f"gateway down: codex exec fails instead of bypassing it ({took:.1f} s)",
        )

        time.sleep(3)  # gateway checkpoint (1 s)
        gw.terminate()
        gw.wait(timeout=20)

    leaked_into = [
        str(path.relative_to(work))
        for home_dir in work.glob("codex-*")
        if home_dir.is_dir()
        for path in home_dir.rglob("*")
        if path.is_file() and not path.is_symlink() and token.encode() in path.read_bytes()
    ]
    check(not leaked_into, f"Codex wrote the gateway token to no file {leaked_into}")

    with SEEN_LOCK:
        seen = list(SEEN)
    with OTLP_LOCK:
        logs = [t["body"] for t in TAPPED if t["signal"] == "logs"]
        all_tapped = list(TAPPED)
        tapped = [t for t in all_tapped if t["signal"] == "traces"]
    (work / "requests.json").write_text(json.dumps(seen, indent=2) + "\n")
    models = {str(s["body"].get("model")) for s in seen}
    check("gpt-down" not in models, "gateway down: no call reached the provider")
    check(
        any(
            i.get("type") == "function_call_output" and TOKEN_HIDDEN in json.dumps(i)
            for s in seen
            for i in s["body"].get("input") or []
            if isinstance(i, dict)
        ),
        "commands run by Codex do not see the gateway token (shell_environment_policy)",
    )
    check(
        any(
            i.get("type") == "function_call_output" and STDIO_RESULT in json.dumps(i)
            for s in seen
            for i in s["body"].get("input") or []
            if isinstance(i, dict)
        ),
        "the stdio MCP tool result went back to the model",
    )
    if requirements_ran:
        offered = {
            name
            for s in seen
            if s["body"].get("model") == "gpt-managed"
            for name in offered_tools(s["body"])
        }
        check(
            not any("bare" in n for n in offered),
            "requirements.toml: the unwrapped MCP server is not offered to the model",
        )

    # What Codex's OpenTelemetry export holds (settles the story's question).
    check(bool(tapped), f"Codex exported traces to the gateway's receiver ({len(tapped)} requests)")
    check(
        all(t["status"] == 200 and t["authorized"] for t in tapped),
        "the receiver accepted every trace export (token from the headers helper)",
    )
    trace_bytes = b"".join(t["body"] for t in tapped)
    content_markers = [PROMPT_TEXT, ANSWER_TEXT, SHELL_OK, SHELL_OUT, STDIO_ARG, STDIO_RESULT]
    check(
        count_leaks(trace_bytes, content_markers) == 0,
        "Codex traces carry no prompt, answer, command, argument or result",
    )
    check(bool(logs), f"Codex exported log events to the gateway's receiver ({len(logs)} requests)")
    check(
        all(t["status"] == 200 and t["authorized"] for t in all_tapped if t["signal"] == "logs"),
        "the receiver accepted every log export (token from the headers helper)",
    )
    log_bytes = b"".join(logs)
    check(
        SHELL_OUT.encode() in log_bytes and STDIO_ARG.encode() in log_bytes,
        "Codex log events carry tool arguments and outputs in clear (the receiver hashes them)",
    )
    gateway_log = (work / "gateway.log").read_bytes()
    check(
        count_leaks(gateway_log, [*content_markers, HTTP_ARG, HTTP_RESULT]) == 0,
        "the gateway's own log holds no tool argument or output",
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
    if args.capture:
        args.capture.mkdir(parents=True, exist_ok=True)
        (args.capture / "requests.json").write_text(json.dumps(seen, indent=2) + "\n")
        (args.capture / "export.jsonl").write_bytes(raw)
        summary = {
            "codex": version,
            "traces_to_receiver": [t["status"] for t in tapped],
            **summarize_otlp_json([*logs, *(t["body"] for t in tapped)]),
        }
        (args.capture / "otlp.json").write_text(json.dumps(summary, indent=2) + "\n")
        # Raw OTLP/JSON requests, one per line (content in clear: fixtures
        # are made from them by e2e/fixtures.py, which replaces it).
        (args.capture / "otlp-traces.jsonl").write_bytes(
            b"".join(t["body"].replace(b"\n", b"") + b"\n" for t in tapped)
        )
        (args.capture / "otlp-logs.jsonl").write_bytes(
            b"".join(body.replace(b"\n", b"") + b"\n" for body in logs)
        )

    for line in check_codex_tools(raw, logs, CODEX_TOOLS, agent="codex-e2e"):
        print("ok   " + line)

    secrets = {
        "prompt": PROMPT_TEXT,
        "answer": ANSWER_TEXT,
        "shell command": SHELL_OK,
        "failed shell command": SHELL_FAIL,
        "shell output": SHELL_OUT,
        "file name": FILE_NAME,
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
    for line in check_export(raw, Expectations(agent="codex-e2e", requirements=requirements_ran)):
        print("ok   " + line)

    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
