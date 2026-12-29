# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the Goose setup (#59).

Starts, on loopback only, and runs the real Goose CLI headless against it:

    goose run ──(gateway token)──▶ undenia-gateway ──▶ fake OpenAI provider
        │                                │
        ├─ stdio extension ─▶ undenia-gateway mcp-stdio ─▶ fake stdio MCP server
        └─ Streamable HTTP extension ───▶ /mcp/docs ─────▶ fake HTTP MCP server

The Goose configuration is written by ``setup_goose.py install``. The fake
provider answers with tool calls, so Goose really calls the MCP tools through
the gateway. Scenarios:

1. ``config``: a session from ``config.yaml``: a model call that calls a stdio
   tool, a Streamable HTTP tool and a tool denied by the gateway policy;
2. ``recipe``: the shipped ``undenia-audited`` recipe, with the real
   ``@modelcontextprotocol/server-filesystem`` (needs ``npx``; skip with
   ``--skip-recipe``);
3. ``failure``: a model call the provider rejects;
4. ``gateway down``: Goose fails fast and nothing reaches the provider.

At the end the gateway journal is exported, checked with both verifiers, and
the script asserts which ``llm.*``, ``mcp.*`` events are there and that no
prompt, answer, tool argument, tool result or token leaked.

Usage (from integrations/goose, after ``cargo build -p undenia-gateway -p undenia-verify``)::

    uv sync
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug --goose /path/to/goose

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

from checks import Expectations, check_export, count_leaks, parse_events  # noqa: E402

PROMPT_TEXT = "PROMPT-MARK-3318 look up the salary of robert"
ANSWER_TEXT = "ANSWER-MARK-9024"
STDIO_ARG = "ARG-MARK-6107 robert salary"
HTTP_ARG = "ARG-MARK-2286 vacation policy"
HTTP_RESULT = "HTTP-RESULT-MARK-7740"
STDIO_RESULT = "STDIO-RESULT-MARK-5521"  # answered by fake_mcp_stdio.py
RECIPE_TASK = "PROMPT-MARK-4471 list the project files"
FILE_NAME = "FILE-MARK-8812.txt"
PROVIDER_KEY = "provider-key-TEST-0002"
TITLE_TEXT = "Audited session"

# Tools Goose offers without any extension (loading skill instructions from
# disk): they have no side effect outside Goose.
LOCAL_TOOLS_ALLOWED = {"load_skill"}
# Directory the recipe's filesystem extension serves (set by main).
WORKDIR: list[str] = ["."]
# Requests the fake provider received, for the checks and the fixtures.
SEEN: list[dict[str, Any]] = []
SEEN_LOCK = threading.Lock()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def tool_named(request: dict[str, Any], suffix: str) -> str | None:
    for tool in request.get("tools") or []:
        name = str(tool.get("function", {}).get("name", ""))
        if name == suffix or name.endswith(f"__{suffix}"):
            return name
    return None


def next_step(request: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """What the fake model does next: ``("tool", call)`` or ``("text", None)``."""
    messages = request.get("messages") or []
    done = sum(1 for m in messages if m.get("role") == "tool")
    model = str(request.get("model", ""))
    plan: list[tuple[str, dict[str, Any]]]
    if model == "gpt-recipe":
        plan = [("list_directory", {"path": WORKDIR[0]})]
    else:
        plan = [
            ("lookup", {"query": STDIO_ARG}),
            ("search", {"q": HTTP_ARG}),
            ("drop_table", {"table": "payroll"}),
        ]
    if not request.get("tools") or done >= len(plan):
        return "text", None
    tool, args = plan[done]
    name = tool_named(request, tool)
    if name is None:
        return "text", None
    return "tool", {
        "id": f"call_{done}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


class FakeOpenAI(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        self._json(200, {"object": "list", "data": [{"id": "gpt-test", "object": "model"}]})

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        with SEEN_LOCK:
            SEEN.append({"path": self.path, "body": request})
        if self.headers.get("authorization") != f"Bearer {PROVIDER_KEY}":
            self._json(401, {"error": {"message": "bad key"}})
            return
        if request.get("model") == "always-fails":
            self._json(
                400, {"error": {"message": "model not found", "type": "invalid_request_error"}}
            )
            return
        kind, call = next_step(request)
        has_tools = bool(request.get("tools"))
        text = ANSWER_TEXT if has_tools else TITLE_TEXT
        message: dict[str, Any] = {"role": "assistant", "content": None if call else text}
        if call:
            message["tool_calls"] = [call]
        finish = "tool_calls" if kind == "tool" else "stop"
        usage = {"prompt_tokens": 21, "completion_tokens": 5, "total_tokens": 26}
        if request.get("stream"):
            self._stream(request, message, finish, usage)
        else:
            self._json(
                200,
                {
                    "id": "chatcmpl-e2e",
                    "object": "chat.completion",
                    "created": 1798000000,
                    "model": request.get("model", "m"),
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": usage,
                },
            )

    def _stream(
        self,
        request: dict[str, Any],
        message: dict[str, Any],
        finish: str,
        usage: dict[str, int],
    ) -> None:
        base = {
            "id": "chatcmpl-e2e",
            "object": "chat.completion.chunk",
            "created": 1798000000,
            "model": request.get("model", "m"),
        }
        chunks: list[dict[str, Any]] = [
            {**base, "choices": [{"index": 0, "delta": {"role": "assistant"}}]}
        ]
        if message.get("tool_calls"):
            call = message["tool_calls"][0]
            chunks.append(
                {
                    **base,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": call["id"],
                                        "type": "function",
                                        "function": {
                                            "name": call["function"]["name"],
                                            "arguments": call["function"]["arguments"],
                                        },
                                    }
                                ]
                            },
                        }
                    ],
                }
            )
        else:
            content = str(message["content"])
            half = len(content) // 2
            for part in (content[:half], content[half:]):
                chunks.append({**base, "choices": [{"index": 0, "delta": {"content": part}}]})
        chunks.append({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
        chunks.append({**base, "choices": [], "usage": usage})
        body = b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in chunks)
        body += b"data: [DONE]\n\n"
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
    """Streamable HTTP MCP server answering with plain JSON (no SSE)."""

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


def run_goose(
    goose: Path, args: list[str], env: dict[str, str], log: Path, timeout: float = 240
) -> tuple[int, float]:
    start = time.monotonic()
    with log.open("wb") as out:
        try:
            proc = subprocess.run(
                [str(goose), *args],
                env=env,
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


def goose_home(work: Path, name: str) -> tuple[Path, dict[str, str]]:
    """An isolated HOME for one Goose run; returns its config dir and env."""
    home = work / name
    (home / "config").mkdir(parents=True)
    env = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "xdg-config"),
        "XDG_DATA_HOME": str(home / "xdg-data"),
        "XDG_STATE_HOME": str(home / "xdg-state"),
        "XDG_CACHE_HOME": str(home / "xdg-cache"),
        "GOOSE_PATH_ROOT": str(home),
        "GOOSE_DISABLE_KEYRING": "1",
        "GOOSE_TELEMETRY_ENABLED": "false",
        "GOOSE_MODE": "auto",
        "GOOSE_CLI_MIN_PRIORITY": "0.0",
        "OTEL_SDK_DISABLED": "true",
        "NO_COLOR": "1",
    }
    return home / "config", env


def mirror_config(config_dir: Path, home: Path) -> None:
    """Goose versions without GOOSE_PATH_ROOT read the XDG location."""
    xdg = home / "xdg-config" / "goose"
    xdg.parent.mkdir(parents=True, exist_ok=True)
    if xdg.exists() or xdg.is_symlink():
        return
    xdg.symlink_to(config_dir, target_is_directory=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--goose", type=Path, default=Path(shutil.which("goose") or "goose"))
    parser.add_argument("--skip-recipe", action="store_true", help="skip the npx-based recipe")
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    parser.add_argument(
        "--capture", type=Path, help="write the provider requests seen to this file (fixtures)"
    )
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    goose = args.goose.resolve()
    work = Path(tempfile.mkdtemp(prefix="undenia-goose-e2e-"))
    print(f"work directory: {work}")
    version = subprocess.run(
        [str(goose), "--version"], capture_output=True, text=True, check=True
    ).stdout.strip()
    print(f"goose {version}")

    provider_port = serve(FakeOpenAI)
    mcp_http_port = serve(FakeMcpHttp)
    gw_port, admin_port = free_port(), free_port()
    gateway = f"http://127.0.0.1:{gw_port}"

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
    gw_cfg.write_text(
        f"""listen: 127.0.0.1:{gw_port}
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
    base_url: http://127.0.0.1:{provider_port}
    api_key: {{ env: FAKE_PROVIDER_KEY }}
mcp:
  servers:
    - name: docs
      url: http://127.0.0.1:{mcp_http_port}/mcp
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
    )
    token = (
        subprocess.run(
            [
                str(gateway_bin),
                "token",
                "--config",
                str(gw_cfg),
                "--agent",
                "goose-e2e",
                "--name",
                "Goose (e2e)",
                "--ttl",
                "3600",
            ],
            check=True,
            capture_output=True,
            env=gw_env,
        )
        .stdout.decode()
        .strip()
    )

    # Keep the environment (proxy and CA settings for npx), minus anything that
    # could configure Goose, a provider or Undenia behind the test's back.
    inherited = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(
            ("GOOSE_", "OPENAI_", "ANTHROPIC_", "OTEL_", "UNDENIA_", "XDG_", "LANGFUSE_")
        )
    }
    base_env = {
        **inherited,
        "PATH": f"{gateway_bin.parent}{os.pathsep}{os.environ.get('PATH', '')}",
        "UNDENIA_TOKEN": token,
        "UNDENIA_GATEWAY_TOKEN": token,
        "LANG": "C.UTF-8",
    }
    setup = [sys.executable, str(ROOT / "setup_goose.py")]

    with process(
        [str(gateway_bin), "serve", "--config", str(gw_cfg)], gw_env, work / "gateway.log"
    ) as gw:
        wait_http(f"{gateway}/healthz")

        # 1. config.yaml written by setup_goose.py
        config_dir, home_env = goose_home(work, "goose-config")
        (config_dir / "config.yaml").write_text(
            f"""extensions:
  developer:
    type: platform
    name: developer
    enabled: false
    bundled: true
  records:
    type: stdio
    name: records
    description: Records lookup
    enabled: true
    cmd: {sys.executable}
    args: [{HERE / "fake_mcp_stdio.py"}]
    envs: {{}}
    env_keys: []
    timeout: 60
  docs:
    type: streamable_http
    name: docs
    description: Documentation search
    enabled: true
    uri: http://127.0.0.1:{mcp_http_port}/mcp
    headers:
      Authorization: Bearer upstream-credential-TEST
    envs: {{}}
    env_keys: []
    timeout: 60
"""
        )
        mirror_config(config_dir, config_dir.parent)
        out = subprocess.run(
            [
                *setup,
                "--config-dir",
                str(config_dir),
                "install",
                "--gateway",
                gateway,
                "--model",
                "gpt-test",
                "--model",
                "always-fails",
                "--http",
                "docs",
                "--gateway-bin",
                str(gateway_bin),
                "--set-default",
                "--strict",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        print(out.stdout.strip())
        check(out.returncode == 0, "setup_goose.py install --strict")
        written = (config_dir / "config.yaml").read_text() + (
            config_dir / "custom_providers" / "undenia.json"
        ).read_text()
        check(token not in written, "the token is not written to Goose's files")
        out = subprocess.run(
            [*setup, "--config-dir", str(config_dir), "check", "--gateway", gateway],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, **home_env},
        )
        print(out.stdout.strip())
        check(out.returncode == 0, "setup_goose.py check: nothing bypasses the gateway")

        env = {**base_env, **home_env}
        code, took = run_goose(
            goose, ["run", "--no-session", "-t", PROMPT_TEXT], env, work / "goose-config.log"
        )
        log = (work / "goose-config.log").read_text(errors="replace")
        print(log[-3000:])
        check(code == 0, f"goose run (config.yaml) succeeds ({took:.1f} s)")
        check(ANSWER_TEXT in log, "Goose received the model's answer through the gateway")

        # 3. a model call the provider rejects
        code, took = run_goose(
            goose,
            ["run", "--no-session", "--model", "always-fails", "-t", PROMPT_TEXT],
            env,
            work / "goose-failure.log",
        )
        log = (work / "goose-failure.log").read_text(errors="replace")
        # Goose 1.40 and older print the error and still exit with status 0.
        check(
            ANSWER_TEXT not in log and (code != 0 or "error" in log.lower()),
            f"a rejected model call is reported as an error by goose ({took:.1f} s)",
        )

        # 2. the shipped recipe with the real filesystem MCP server
        recipe = ROOT / "recipes" / "undenia-audited.yaml"
        code, _ = run_goose(
            goose, ["recipe", "validate", str(recipe)], env, work / "goose-validate.log"
        )
        check(code == 0, "goose recipe validate: undenia-audited is valid")

        recipe_ran = False
        if not args.skip_recipe:
            recipe_dir, recipe_env = goose_home(work, "goose-recipe")
            mirror_config(recipe_dir, recipe_dir.parent)
            out = subprocess.run(
                [
                    *setup,
                    "--config-dir",
                    str(recipe_dir),
                    "install",
                    "--gateway",
                    gateway,
                    "--model",
                    "gpt-recipe",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            check(out.returncode == 0, "setup_goose.py install (provider only)")
            workdir = work / "project"
            workdir.mkdir()
            (workdir / FILE_NAME).write_text("FILE-CONTENT-MARK-1290\n")
            WORKDIR[0] = str(workdir)
            env = {**base_env, **recipe_env}
            code, took = run_goose(
                goose,
                [
                    "run",
                    "--no-session",
                    "--recipe",
                    str(recipe),
                    "--params",
                    f"task={RECIPE_TASK}",
                    "--params",
                    "model=gpt-recipe",
                    "--params",
                    f"gateway={gateway}",
                    "--params",
                    f"workdir={workdir}",
                ],
                env,
                work / "goose-recipe.log",
                timeout=420,
            )
            log = (work / "goose-recipe.log").read_text(errors="replace")
            print(log[-3000:])
            check(code == 0, f"goose run --recipe undenia-audited succeeds ({took:.1f} s)")
            recipe_ran = True

        # 5. no custom provider: Goose's built-in OpenAI provider, set by
        # environment variables only (OPENAI_HOST + OPENAI_BASE_PATH work on
        # every supported Goose version; OPENAI_BASE_URL only on recent ones).
        _, plain_env = goose_home(work, "goose-openai-env")
        code, took = run_goose(
            goose,
            ["run", "--no-session", "-t", PROMPT_TEXT],
            {
                **base_env,
                **plain_env,
                "GOOSE_PROVIDER": "openai",
                "GOOSE_MODEL": "gpt-env",
                "OPENAI_HOST": gateway,
                "OPENAI_BASE_PATH": "openai/v1/chat/completions",
                "OPENAI_API_KEY": token,
            },
            work / "goose-openai-env.log",
        )
        log = (work / "goose-openai-env.log").read_text(errors="replace")
        check(
            code == 0 and ANSWER_TEXT in log,
            f"built-in OpenAI provider pointed at the gateway by environment ({took:.1f} s)",
        )

        # 4. gateway unreachable: Goose fails, nothing reaches the provider
        down_dir, down_env = goose_home(work, "goose-down")
        mirror_config(down_dir, down_dir.parent)
        subprocess.run(
            [
                *setup,
                "--config-dir",
                str(down_dir),
                "install",
                "--gateway",
                f"http://127.0.0.1:{free_port()}",
                "--model",
                "gpt-down",
                "--set-default",
            ],
            check=True,
            capture_output=True,
        )
        code, took = run_goose(
            goose,
            ["run", "--no-session", "-t", PROMPT_TEXT],
            {**base_env, **down_env},
            work / "goose-down.log",
            timeout=180,
        )
        log = (work / "goose-down.log").read_text(errors="replace")
        check(
            ANSWER_TEXT not in log and (code != 0 or "error" in log.lower()),
            f"gateway down: goose run fails instead of bypassing it ({took:.1f} s)",
        )

        time.sleep(3)  # gateway checkpoint (1 s)
        gw.terminate()
        gw.wait(timeout=20)

    leaked_into = [
        str(path.relative_to(work))
        for home in work.glob("goose-*")
        if home.is_dir()
        for path in home.rglob("*")
        if path.is_file() and not path.is_symlink() and token.encode() in path.read_bytes()
    ]
    check(not leaked_into, f"Goose wrote the gateway token to no file {leaked_into}")

    with SEEN_LOCK:
        seen = list(SEEN)
    if args.capture:
        args.capture.write_text(json.dumps(seen, indent=2) + "\n")
    models = {str(s["body"].get("model")) for s in seen}
    offered = {
        str(t.get("function", {}).get("name"))
        for s in seen
        if s["body"].get("model") == "gpt-test"
        for t in s["body"].get("tools") or []
    }
    extra = sorted(n for n in offered if not n.startswith(("records__", "docs__")))
    print(f"tools offered to the model besides the routed extensions: {extra}")
    check(
        set(extra) <= LOCAL_TOOLS_ALLOWED,
        "strict setup: the model is only offered tools routed through the gateway",
    )
    check("gpt-down" not in models, "gateway down: no call reached the provider")
    check(
        any(
            m.get("role") == "tool" and STDIO_RESULT in json.dumps(m)
            for s in seen
            for m in s["body"].get("messages") or []
        ),
        "the stdio tool result went back to the model",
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

    secrets = {
        "prompt": PROMPT_TEXT,
        "answer": ANSWER_TEXT,
        "stdio tool argument": STDIO_ARG,
        "HTTP tool argument": HTTP_ARG,
        "stdio tool result": STDIO_RESULT,
        "HTTP tool result": HTTP_RESULT,
        "provider key": PROVIDER_KEY,
        "upstream MCP credential": "upstream-credential-TEST",
        "gateway token": token,
        "name from the prompt": "robert",
        "word from the prompt": "salary",
    }
    env_requests = [
        e
        for e in parse_events(export.read_bytes())
        if e["kind"] == "llm.request" and e["data"].get("model") == "gpt-env"
    ]
    check(bool(env_requests), "built-in OpenAI provider: model calls recorded by the gateway")
    if recipe_ran:
        secrets |= {"recipe task": RECIPE_TASK, "file name": FILE_NAME}
    raw = export.read_bytes()
    check(
        count_leaks(raw, secrets.values()) == 0,
        f"export holds none of the {len(secrets)} prompt, answer, tool, key and token values",
    )
    for line in check_export(raw, Expectations(agent="goose-e2e", recipe=recipe_ran)):
        print("ok   " + line)

    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
