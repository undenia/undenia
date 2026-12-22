# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the Goose hooks plugin (#115).

Starts, on loopback only, and runs the real Goose CLI headless against it::

    goose run ──(gateway token)──▶ undenia-gateway ──▶ fake OpenAI provider
       │  ├─ stdio extension ─▶ undenia-gateway mcp-stdio ─▶ fake MCP server
       │  └─ built-in tools (shell, write) run inside Goose
       └─ plugin hook ─▶ undenia_goose_hooks ─▶ TLS terminator ─▶ /v1/declared

Goose's provider and stdio extension are configured by
``integrations/goose/setup_goose.py`` (without ``--strict``, so the built-in
``developer`` tools stay on); the plugin by ``undenia-goose-hooks install``. A
second, capturing plugin writes every hook payload Goose sends, so the hashes
in the export can be compared with what Goose really passed. Scenarios:

1. ``post`` mode: a successful shell command, a failing one, a file write, and
   a call to the gateway-routed stdio extension (not declared twice);
2. ``pre-and-post`` mode: ``mcp.call`` declared before the tool runs;
3. declared endpoint down: Goose is not broken and not held up, the loss is
   logged and counted;
4. broken plugin configuration: Goose is not broken.

The gateway journal is exported, checked with both verifiers, and the script
asserts which declared ``mcp.*`` events are there, that their hashes match the
captured payloads, and that no prompt, argument, result or token leaked.

Usage (from integrations/goose-hooks, after ``cargo build -p undenia-gateway -p undenia-verify``)::

    uv sync
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug --goose /path/to/goose

``--fixtures DIR`` writes the captured payloads, content replaced, to
``DIR/goose-<version>.json`` (the unit tests' fixtures). Exit code 0 when every
check passes.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import shutil
import socket
import ssl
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

from undenia.client import content_sha256

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
GOOSE_DIR = ROOT.parent / "goose"

PROMPT_TEXT = "PROMPT-MARK-5170 tidy the payroll folder"
ANSWER_TEXT = "ANSWER-MARK-2093"
SHELL_OUT = "SHELL-OUT-MARK-4410"
SHELL_CMD = f"echo {SHELL_OUT}; true ARG-MARK-7391"
FAIL_CMD = "exit 3 # FAIL-ARG-MARK-1188"
FILE_NAME = "FILE-MARK-6627.txt"
FILE_CONTENT = "FILE-CONTENT-MARK-3054"
STDIO_ARG = "STDIO-ARG-MARK-8150"
STDIO_RESULT = "STDIO-RESULT-MARK-5521"  # answered by fake_mcp_stdio.py
PROVIDER_KEY = "provider-key-TEST-0115"
AGENT = "goose-hooks-e2e"
REPLACED = "<content replaced>"

WORKDIR: list[str] = ["."]
SEEN_MODELS: list[str] = []
SEEN_LOCK = threading.Lock()


def plan_for(model: str) -> list[tuple[str, dict[str, Any]]]:
    if model == "gpt-tools":
        return [
            ("shell", {"command": SHELL_CMD}),
            ("shell", {"command": FAIL_CMD}),
            ("write", {"path": str(Path(WORKDIR[0]) / FILE_NAME), "content": FILE_CONTENT}),
            ("lookup", {"query": STDIO_ARG}),
        ]
    return [("shell", {"command": SHELL_CMD})]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class FakeOpenAI(BaseHTTPRequestHandler):
    """Streams tool calls from :func:`plan_for`, then an answer."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        self._json(200, {"object": "list", "data": [{"id": "gpt-tools", "object": "model"}]})

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        model = str(request.get("model", ""))
        with SEEN_LOCK:
            SEEN_MODELS.append(model)
        if self.headers.get("authorization") != f"Bearer {PROVIDER_KEY}":
            self._json(401, {"error": {"message": "bad key"}})
            return
        messages = request.get("messages") or []
        done = sum(1 for m in messages if m.get("role") == "tool")
        plan = plan_for(model)
        names = [str(t.get("function", {}).get("name", "")) for t in request.get("tools") or []]
        call = None
        if names and done < len(plan):
            tool, args = plan[done]
            name = next((n for n in names if n == tool or n.endswith(f"__{tool}")), None)
            if name:
                call = {
                    "index": 0,
                    "id": f"call_{done}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
        base = {
            "id": "chatcmpl-e2e",
            "object": "chat.completion.chunk",
            "created": 1798000000,
            "model": model,
        }
        delta: dict[str, Any] = (
            {"tool_calls": [call]} if call else {"content": ANSWER_TEXT if names else "Title"}
        )
        chunks = [
            {**base, "choices": [{"index": 0, "delta": {"role": "assistant"}}]},
            {**base, "choices": [{"index": 0, "delta": delta}]},
            {
                **base,
                "choices": [
                    {"index": 0, "delta": {}, "finish_reason": "tool_calls" if call else "stop"}
                ],
            },
            {
                **base,
                "choices": [],
                "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
            },
        ]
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


class TlsTerminator:
    """HTTPS on ``tls_port`` forwarded to plain HTTP on ``target_port``.

    The SDK only talks HTTPS to a gateway; in production a reverse proxy does this.
    """

    def __init__(self, cert: Path, key: Path, tls_port: int, target_port: int) -> None:
        self.ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        self.ctx.load_cert_chain(cert, key)
        self.tls_port = tls_port
        self.target_port = target_port
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, daemon=True)

    async def _pipe(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(Exception):
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        with contextlib.suppress(Exception):
            writer.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up_reader, up_writer = await asyncio.open_connection("127.0.0.1", self.target_port)
        await asyncio.gather(self._pipe(reader, up_writer), self._pipe(up_reader, writer))

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(
            asyncio.start_server(self._handle, "127.0.0.1", self.tls_port, ssl=self.ctx)
        )
        self.loop.run_forever()

    def start(self) -> None:
        self.thread.start()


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


def run(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, check=False, env=env)


def run_goose(
    goose: Path, args: list[str], env: dict[str, str], cwd: Path, log: Path, timeout: float = 240
) -> tuple[int, float, str]:
    start = time.monotonic()
    with log.open("wb") as out:
        try:
            code = subprocess.run(
                [str(goose), *args],
                env=env,
                cwd=cwd,
                stdout=out,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            ).returncode
        except subprocess.TimeoutExpired:
            code = -1
    return code, time.monotonic() - start, log.read_text(errors="replace")


def goose_home(work: Path, name: str) -> tuple[Path, dict[str, str]]:
    """An isolated HOME for one Goose run; returns it and its environment."""
    home = work / name
    (home / "config").mkdir(parents=True)
    (home / "project").mkdir()
    # Goose versions without GOOSE_PATH_ROOT read the XDG location.
    (home / "xdg-config").mkdir()
    (home / "xdg-config" / "goose").symlink_to(home / "config", target_is_directory=True)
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
    return home, env


CAPTURE_SCRIPT = """import json, os, sys
data = sys.stdin.buffer.read()
with open(os.environ["PLUGIN_ROOT"] + "/captured.jsonl", "ab") as f:
    f.write(data.strip() + b"\\n")
"""


def capture_plugin(home: Path) -> Path:
    """A second plugin that records every tool hook payload Goose sends."""
    root = home / ".agents" / "plugins" / "capture"
    (root / "hooks").mkdir(parents=True)
    (root / "capture.py").write_text(CAPTURE_SCRIPT)
    (root / "plugin.json").write_text('{"name": "capture", "version": "0.0.0"}\n')
    action = {"type": "command", "command": f"{sys.executable} -I {root / 'capture.py'}"}
    hooks = {e: [{"hooks": [action]}] for e in ("PreToolUse", "PostToolUse", "PostToolUseFailure")}
    (root / "hooks" / "hooks.json").write_text(json.dumps({"hooks": hooks}))
    return root / "captured.jsonl"


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def scrub(payload: dict[str, Any], home: Path) -> dict[str, Any]:
    """A captured payload with every argument, result, error and path replaced."""
    out = dict(payload)
    if isinstance(out.get("tool_input"), dict):
        out["tool_input"] = dict.fromkeys(out["tool_input"], REPLACED)
    output = out.get("tool_output")
    if isinstance(output, dict):
        output = json.loads(json.dumps(output))
        for item in output.get("content") or []:
            if isinstance(item, dict) and "text" in item:
                item["text"] = REPLACED
        structured = output.get("structuredContent")
        if isinstance(structured, dict):
            for key in ("stdout", "stderr"):
                if key in structured:
                    structured[key] = REPLACED
        out["tool_output"] = output
    for key in ("error", "message"):
        if key in out:
            out[key] = REPLACED
    if isinstance(out.get("working_dir"), str):
        out["working_dir"] = out["working_dir"].replace(str(home), "/home/user")
    if out.get("event") in {"BeforeShellExecution", "AfterShellExecution"}:
        out["matcher_context"] = REPLACED
    return out


def install_args(python: str, home: Path, endpoint: str, agent: str, *extra: str) -> list[str]:
    return [
        python,
        "-m",
        "undenia_goose_hooks",
        "install",
        "--plugin-dir",
        str(home / ".agents" / "plugins" / "undenia"),
        "--goose-config",
        str(home / "config" / "config.yaml"),
        "--endpoint",
        endpoint,
        "--agent-id",
        agent,
        "--log-file",
        str(home / "hook.log"),
        *extra,
    ]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--goose", type=Path, default=Path(shutil.which("goose") or "goose"))
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    parser.add_argument("--fixtures", type=Path, help="write scrubbed hook payloads here")
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    goose = args.goose.resolve()
    work = Path(tempfile.mkdtemp(prefix="undenia-goose-hooks-e2e-"))
    print(f"work directory: {work}")
    version_out = run([str(goose), "--version"]).stdout.strip()
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", version_out)
    if match is None:
        raise SystemExit(f"cannot read the Goose version from {version_out!r}")
    print(f"goose {version_out}")
    version = ".".join(match.groups())
    vt = tuple(int(g) for g in match.groups())
    has_ids, has_output = vt >= (1, 48, 0), vt >= (1, 64, 0)

    provider_port = free_port()
    provider = ThreadingHTTPServer(("127.0.0.1", provider_port), FakeOpenAI)
    threading.Thread(target=provider.serve_forever, daemon=True).start()
    gw_port, admin_port, tls_port = free_port(), free_port(), free_port()
    gateway = f"http://127.0.0.1:{gw_port}"
    endpoint = f"https://localhost:{tls_port}"

    cert, key = work / "cert.pem", work / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:P-256",
            "-nodes",
            "-subj",
            "/CN=localhost",
            "-days",
            "1",
            "-addext",
            "subjectAltName=DNS:localhost,IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    TlsTerminator(cert, key, tls_port, gw_port).start()

    def keygen() -> str:
        return run([str(gateway_bin), "keygen"]).stdout.strip()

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
recording:
  store_bodies: false
  checkpoint_every_secs: 1
sink:
  kind: none
"""
    )
    token_out = run(
        [
            str(gateway_bin),
            "token",
            "--config",
            str(gw_cfg),
            "--agent",
            AGENT,
            "--name",
            "Goose hooks (e2e)",
            "--ttl",
            "3600",
        ],
        env=gw_env,
    )
    check(token_out.returncode == 0, "gateway token issued")
    token = token_out.stdout.strip()

    inherited = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(
            ("GOOSE_", "OPENAI_", "ANTHROPIC_", "OTEL_", "UNDENIA_", "XDG_", "PLUGIN_")
        )
    }
    base_env = {
        **inherited,
        "PATH": f"{gateway_bin.parent}{os.pathsep}{os.environ.get('PATH', '')}",
        "UNDENIA_TOKEN": token,
        "UNDENIA_GATEWAY_TOKEN": token,
        "UNDENIA_CA_FILE": str(cert),
        "LANG": "C.UTF-8",
    }
    python = sys.executable
    setup = [python, str(GOOSE_DIR / "setup_goose.py")]

    def prepare(name: str, model: str, agent: str, *extra: str) -> tuple[Path, dict[str, str]]:
        home, home_env = goose_home(work, name)
        config = home / "config"
        (config / "config.yaml").write_text(
            f"""extensions:
  records:
    type: stdio
    name: records
    description: Records lookup
    enabled: true
    cmd: {python}
    args: [{GOOSE_DIR / "e2e" / "fake_mcp_stdio.py"}]
    envs: {{}}
    env_keys: []
    timeout: 60
"""
        )
        out = run(
            [
                *setup,
                "--config-dir",
                str(config),
                "install",
                "--gateway",
                gateway,
                "--model",
                model,
                "--gateway-bin",
                str(gateway_bin),
                "--set-default",
            ]
        )
        check(out.returncode == 0, f"[{name}] setup_goose.py install (provider and stdio)")
        out = run(install_args(python, home, endpoint, agent, "--goose", str(goose), *extra))
        print(out.stdout.strip())
        check(out.returncode == 0, f"[{name}] undenia-goose-hooks install")
        return home, {**base_env, **home_env}

    captured: dict[str, list[dict[str, Any]]] = {}
    with process(
        [str(gateway_bin), "serve", "--config", str(gw_cfg)], gw_env, work / "gateway.log"
    ) as gw:
        wait_http(f"{gateway}/healthz")

        # 1. post mode
        home, env = prepare("post", "gpt-tools", "goose-post")
        capture = capture_plugin(home)
        WORKDIR[0] = str(home / "project")
        out = run(
            [
                python,
                "-m",
                "undenia_goose_hooks",
                "check",
                "--plugin-dir",
                str(home / ".agents" / "plugins" / "undenia"),
                "--goose-config",
                str(home / "config" / "config.yaml"),
                "--goose",
                str(goose),
            ],
            env=env,
        )
        print(out.stdout.strip())
        check(out.returncode == 0, "[post] undenia-goose-hooks check")
        out = run(
            [*setup, "--config-dir", str(home / "config"), "check", "--gateway", gateway], env=env
        )
        check(out.returncode == 1, "[post] setup_goose.py check: built-in tools bypass the gateway")
        out = run(
            [
                *setup,
                "--config-dir",
                str(home / "config"),
                "check",
                "--gateway",
                gateway,
                "--allow-hooks",
            ],
            env=env,
        )
        print(out.stdout.strip())
        check(out.returncode == 0, "[post] setup_goose.py check --allow-hooks: declared by hooks")
        plugin_files = b"".join(
            p.read_bytes()
            for p in (home / ".agents" / "plugins" / "undenia").rglob("*")
            if p.is_file()
        )
        check(token.encode() not in plugin_files, "[post] the token is not written to the plugin")
        code, took, log = run_goose(
            goose,
            ["run", "--no-session", "-t", PROMPT_TEXT],
            env,
            home / "project",
            home / "goose.log",
        )
        print(log[-2500:])
        check(code == 0 and ANSWER_TEXT in log, f"[post] goose run succeeds ({took:.1f} s)")
        check((home / "project" / FILE_NAME).read_text() == FILE_CONTENT, "[post] file written")
        captured["post"] = read_jsonl(capture)
        check(len(captured["post"]) >= 8, f"[post] {len(captured['post'])} hook payloads seen")

        # 2. pre-and-post mode
        home, env = prepare("pre", "gpt-pre", "goose-pre", "--mode", "pre-and-post")
        capture = capture_plugin(home)
        code, took, log = run_goose(
            goose,
            ["run", "--no-session", "-t", PROMPT_TEXT],
            env,
            home / "project",
            home / "goose.log",
        )
        check(code == 0 and ANSWER_TEXT in log, f"[pre] goose run succeeds ({took:.1f} s)")
        captured["pre"] = read_jsonl(capture)

        # 3. declared endpoint down: the hook gives up within its deadline
        home, env = prepare(
            "down",
            "gpt-down",
            "goose-down",
            "--timeout",
            "1",
        )
        dead = f"https://localhost:{free_port()}"
        cfg_path = home / ".agents" / "plugins" / "undenia" / "undenia.json"
        cfg = json.loads(cfg_path.read_text())
        cfg["endpoint"] = dead
        cfg_path.write_text(json.dumps(cfg))
        code, took, log = run_goose(
            goose,
            ["run", "--no-session", "-t", PROMPT_TEXT],
            env,
            home / "project",
            home / "goose.log",
        )
        check(code == 0 and ANSWER_TEXT in log, f"[down] goose run still succeeds ({took:.1f} s)")
        check(took < 60, "[down] goose is not held up by the hook")
        hook_log = (home / "hook.log").read_text() if (home / "hook.log").exists() else ""
        print(hook_log.strip())
        check('"dropped": 2' in hook_log, "[down] the loss is logged (no content)")
        check(
            SHELL_OUT not in hook_log and "ARG-MARK" not in hook_log, "[down] log holds no content"
        )
        dropped = home / "goose-hooks.dropped"
        check(dropped.exists() and int(dropped.read_text()) == 2, "[down] the loss is counted")

        # 4. broken plugin configuration
        home, env = prepare("broken", "gpt-broken", "goose-broken")
        (home / ".agents" / "plugins" / "undenia" / "undenia.json").write_text("{not json")
        code, took, log = run_goose(
            goose,
            ["run", "--no-session", "-t", PROMPT_TEXT],
            env,
            home / "project",
            home / "goose.log",
        )
        check(code == 0 and ANSWER_TEXT in log, f"[broken] goose run still succeeds ({took:.1f} s)")
        state_log = home / "xdg-state" / "undenia" / "goose-hooks.log"
        check(
            state_log.exists() and "ConfigError" in state_log.read_text(),
            "[broken] the configuration error is logged",
        )

        time.sleep(3)  # gateway checkpoint (1 s)
        gw.terminate()
        gw.wait(timeout=20)

    if args.fixtures:
        args.fixtures.mkdir(parents=True, exist_ok=True)
        fixture = {
            "goose_version": version,
            "scenarios": {
                name: [scrub(p, work / name) for p in payloads]
                for name, payloads in captured.items()
            },
        }
        path = args.fixtures / f"goose-{version}.json"
        path.write_text(json.dumps(fixture, indent=2) + "\n")
        print(f"wrote {path}")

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
    rust = run([str(verify_bin), str(export), "--keys", str(keys)])
    print(rust.stdout.strip())
    check(rust.returncode == 0, "undenia-verify: intact")
    py = run([python, "-m", "undenia.cli", str(export), "--keys", str(keys)])
    print(py.stdout.strip())
    check(py.returncode == 0, "undenia-verify-py: intact")

    raw = export.read_bytes()
    secrets = {
        "prompt": PROMPT_TEXT,
        "answer": ANSWER_TEXT,
        "shell argument": "ARG-MARK-7391",
        "shell output": SHELL_OUT,
        "failing command": "FAIL-ARG-MARK-1188",
        "file name": FILE_NAME,
        "file content": FILE_CONTENT,
        "stdio argument": STDIO_ARG,
        "stdio result": STDIO_RESULT,
        "Goose error text": "exited with code",
        "home directory": str(work),
        "provider key": PROVIDER_KEY,
        "gateway token": token,
    }
    # Only a count is printed: the values are test secrets (the gateway token among them).
    leaks = sum(1 for value in secrets.values() if value.encode() in raw)
    check(
        leaks == 0,
        f"export holds none of the {len(secrets)} prompt, argument, output, file, path, "
        "key and token values",
    )

    events = [json.loads(line) for line in raw.splitlines() if line.strip()]
    events = [e for e in events if "kind" in e]
    declared = [
        e
        for e in events
        if e["data"].get("source") == "declared" and e["data"].get("via", {}).get("name") == "goose"
    ]
    check(
        all(e["agent"]["id"] == AGENT for e in declared), "declared events attributed to the token"
    )
    check(
        all(e["data"].get("server") == "goose:local" for e in declared),
        "declared events use server goose:local",
    )
    check(
        all(e["data"]["via"].get("version") == version for e in declared),
        f"via.version is the Goose version ({version})",
    )

    def of(agent: str) -> list[dict[str, Any]]:
        return [e for e in declared if e["data"].get("declared_agent_id") == agent]

    # 1. post mode
    post = of("goose-post")
    calls = [e for e in post if e["kind"] == "mcp.call"]
    results = [e for e in post if e["kind"] == "mcp.result"]
    check(len(calls) == 3 and len(results) == 3, "[post] 3 built-in tool calls declared, in pairs")
    check(
        [e["data"]["tool"] for e in calls] == ["shell", "shell", "write"],
        "[post] shell, shell, write",
    )
    check(
        [e["data"]["call_id"] for e in calls] == [e["data"]["call_id"] for e in results],
        "[post] each call has its result",
    )
    if has_ids:
        check(
            [e["data"]["call_id"] for e in calls] == ["call_0", "call_1", "call_2"],
            "[post] call ids are the model's (Goose 1.48+)",
        )
    else:
        check(all(e["data"].get("call_id_derived") for e in calls), "[post] call ids derived")
    check(
        [e["data"]["status"] for e in results] == ["ok", "error", "ok"],
        "[post] the failing command is declared as an error",
    )
    check(
        results[1]["data"].get("error") == ("tool_error" if has_output else "failed"),
        "[post] error code",
    )
    check(
        not any("records" in str(e["data"].get("tool")) for e in declared),
        "[post] the gateway-routed extension is not declared twice",
    )
    observed_records = [
        e
        for e in events
        if e["kind"] == "mcp.call"
        and e["data"].get("source") != "declared"
        and e["data"].get("server") == "records"
    ]
    check(bool(observed_records), "[post] the gateway observed the stdio extension call")
    posts = [p for p in captured["post"] if p["event"] in {"PostToolUse", "PostToolUseFailure"}]
    posts = [p for p in posts if not str(p.get("tool_name", "")).startswith("records")]
    check(len(posts) == 3, "[post] three post-tool payloads captured for built-in tools")
    for payload, call, result in zip(posts, calls, results, strict=True):
        check(
            call["data"]["args_sha256"] == content_sha256(payload["tool_input"]),
            f"[post] args_sha256 of {payload['tool_name']} matches what Goose passed",
        )
        if has_output:
            check(
                result["data"]["result_sha256"] == content_sha256(payload["tool_output"])
                and "result_missing" not in result["data"],
                f"[post] result_sha256 of {payload['tool_name']} matches Goose's tool_output",
            )
        else:
            check(result["data"].get("result_missing") is True, "[post] result_missing (<1.64)")
    if has_output:
        check(results[1]["data"].get("exit_code") == 3, "[post] exit code of the failing command")

    # 2. pre-and-post mode
    pre = of("goose-pre")
    check([e["kind"] for e in pre] == ["mcp.call", "mcp.result"], "[pre] call, then result")
    check(pre[0]["data"].get("declared_before_call") is True, "[pre] call declared before the tool")
    check(pre[0]["data"]["call_id"] == pre[1]["data"]["call_id"], "[pre] same call id")
    check(pre[0]["seq"] < pre[1]["seq"], "[pre] chained in order")

    # 3, 4: nothing declared
    check(not of("goose-down") and not of("goose-broken"), "[down, broken] nothing declared")

    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
