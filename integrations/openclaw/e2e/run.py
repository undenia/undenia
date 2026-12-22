# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the OpenClaw connector (#56).

Starts, on loopback only:

    fake OpenAI provider ◀── undenia-gateway ◀── openclaw agent exec (+ @undenia/openclaw)
                                   ▲                      │
                                   └─ TLS terminator ◀────┘ declared events

OpenClaw sends its model calls through ``undenia-gateway`` (which records what
really leaves for the provider) and the plugin declares every model call and
tool call to the same gateway (``POST /v1/declared``). The gateway journal is
then exported and checked with both verifiers, and the script asserts that the
declared events are there, that strict mode blocked the tool call when Undenia
was down, and that no prompt, answer, file content or key leaked.

Usage (from integrations/openclaw, after ``pnpm build`` and
``cargo build -p undenia-gateway -p undenia-verify``)::

    python3 e2e/run.py --bin-dir ../../target/debug --openclaw-bin /path/to/.bin/openclaw

Python 3.11+, standard library only. The Python verifier runs from
``sdks/python`` with ``uv`` (override with ``--verify-py``). Exit code 0 when
every check passes.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import shlex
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

HERE = Path(__file__).resolve().parent
PLUGIN_ROOT = HERE.parent
REPO = PLUGIN_ROOT.parent.parent
PROMPT_TEXT = "PROMPT-MARK-7731 summarise the payroll of alice"
ANSWER_TEXT = "ANSWER-MARK-4410 done"
FILE_TEXT = "FILE-MARK-3317 the secret plan"
WRITTEN_TEXT = "WRITTEN-MARK-8804"
PROVIDER_KEY = "provider-key-TEST-0001"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class FakeOpenAI(BaseHTTPRequestHandler):
    """Chat Completions, streamed. A user message holds ``DO:read:<path>`` or
    ``DO:write:<path>``: the first answer is that tool call, then a final text."""

    seen: list[dict[str, Any]] = []

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        FakeOpenAI.seen.append(request)
        if self.headers.get("authorization") != f"Bearer {PROVIDER_KEY}":
            self._json(401, {"error": {"message": "bad key"}})
            return
        messages = request.get("messages", [])
        users = json.dumps([m.get("content") for m in messages if m.get("role") == "user"])
        tool_done = any(m.get("role") == "tool" for m in messages)
        call = None
        for verb in ("read", "write"):
            marker = f"DO:{verb}:"
            if marker in users and not tool_done:
                path = users.split(marker, 1)[1].split()[0].strip("\\\"'],")
                args = {"path": path, "content": WRITTEN_TEXT} if verb == "write" else {"path": path}
                call = {
                    "index": 0,
                    "id": "call_e2e_1",
                    "type": "function",
                    "function": {"name": verb, "arguments": json.dumps(args)},
                }
        base = {"id": f"chatcmpl-e2e-{len(FakeOpenAI.seen)}", "object": "chat.completion.chunk", "created": 1798000000, "model": request.get("model", "m")}
        delta = {"role": "assistant", "tool_calls": [call]} if call else {"role": "assistant", "content": ANSWER_TEXT}
        chunks = [
            {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {
                **base,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if call else "stop"}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14},
            },
        ]
        raw = b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in chunks) + b"data: [DONE]\n\n"
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class TlsTerminator:
    """HTTPS on ``tls_port`` forwarded to plain HTTP on ``target_port`` (the SDK
    only talks HTTPS to a gateway; in production a reverse proxy does this)."""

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
        self.server = self.loop.run_until_complete(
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
            return  # the server answers
        except OSError:
            time.sleep(0.5)
        else:
            return
    raise SystemExit(f"timeout waiting for {url}")


def check(condition: bool, message: str) -> None:
    print(("ok   " if condition else "FAIL ") + message)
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


def openclaw_config(work: Path, gw_port: int, token: str, plugin: dict[str, Any]) -> Path:
    config = {
        "agents": {"defaults": {"model": {"primary": "fake/fake-model"}}},
        "models": {
            "mode": "merge",
            "providers": {
                "fake": {
                    # Model traffic goes through undenia-gateway, with the gateway token.
                    "baseUrl": f"http://127.0.0.1:{gw_port}/openai/v1",
                    "apiKey": token,
                    "api": "openai-completions",
                    "models": [
                        {
                            "id": "fake-model",
                            "name": "Fake",
                            "reasoning": False,
                            "input": ["text"],
                            "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                            "contextWindow": 128000,
                            "maxTokens": 4096,
                        }
                    ],
                }
            },
        },
        "plugins": {
            "load": {"paths": [str(PLUGIN_ROOT)]},
            "entries": {
                "undenia": {"enabled": True, "hooks": {"allowConversationAccess": True}, "config": plugin}
            },
        },
    }
    path = work / f"openclaw-{os.urandom(4).hex()}.json"
    path.write_text(json.dumps(config))
    return path


def run_openclaw(
    bin_path: str, work: Path, config: Path, message: str, env: dict[str, str], log: Path
) -> tuple[int, dict[str, Any] | None, Path]:
    workspace = work / f"ws-{os.urandom(4).hex()}"
    workspace.mkdir()
    (workspace / "note.txt").write_text(FILE_TEXT + "\n")
    args = [bin_path, "agent", "exec", "--config", str(config), "--cwd", str(workspace)]
    args += ["--model", "fake/fake-model", "--json", message]
    with log.open("wb") as err:
        proc = subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=err, timeout=600, check=False)
    try:
        out = json.loads(proc.stdout)
    except ValueError:
        out = None
    return proc.returncode, out, workspace


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--openclaw-bin", default=shutil.which("openclaw"))
    parser.add_argument(
        "--verify-py",
        default=f"uv run --quiet --project {REPO / 'sdks' / 'python'} undenia-verify-py",
        help="command that runs the Python verifier",
    )
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    if not args.openclaw_bin:
        raise SystemExit("openclaw not found: pass --openclaw-bin")
    check((PLUGIN_ROOT / "dist" / "index.js").exists(), "plugin is built (pnpm build)")
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    work = Path(tempfile.mkdtemp(prefix="undenia-openclaw-e2e-"))
    print(f"work directory: {work}")

    provider_port, gw_port, admin_port, tls_port, dead_port = (free_port() for _ in range(5))
    provider = ThreadingHTTPServer(("127.0.0.1", provider_port), FakeOpenAI)
    threading.Thread(target=provider.serve_forever, daemon=True).start()

    cert, key = work / "cert.pem", work / "key.pem"
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
            "-nodes", "-subj", "/CN=localhost", "-days", "1",
            "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
            "-keyout", str(key), "-out", str(cert),
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip
    TlsTerminator(cert, key, tls_port, gw_port).start()

    def keygen() -> str:
        out = subprocess.run([str(gateway_bin), "keygen"], check=True, capture_output=True)
        return out.stdout.decode().strip()

    env = {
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
    token = (
        subprocess.run(
            [str(gateway_bin), "token", "--config", str(gw_cfg), "--agent", "openclaw-host",
             "--name", "OpenClaw host", "--ttl", "3600"],
            check=True,
            capture_output=True,
            env=env,
        )
        .stdout.decode()
        .strip()
    )  # fmt: skip

    home = work / "home"
    home.mkdir()
    oc_env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        "NO_COLOR": "1",
        "UNDENIA_TOKEN": token,
        "UNDENIA_CA_FILE": str(cert),
    }
    endpoint = f"https://localhost:{tls_port}"
    dead = f"https://localhost:{dead_port}"  # nothing listens: Undenia is "down"

    with process([str(gateway_bin), "serve", "--config", str(gw_cfg)], env, work / "gateway.log"):
        wait_http(f"http://127.0.0.1:{gw_port}/")

        cfg = openclaw_config(work, gw_port, token, {"endpoint": endpoint})
        code, out, _ = run_openclaw(args.openclaw_bin, work, cfg, f"{PROMPT_TEXT} DO:read:note.txt", oc_env, work / "openclaw.log")
        check(code == 0 and out is not None and out.get("final") == ANSWER_TEXT, "OpenClaw answers through undenia-gateway")

        cfg = openclaw_config(work, gw_port, token, {"endpoint": endpoint, "strict": True})
        code, out, ws = run_openclaw(args.openclaw_bin, work, cfg, "DO:write:out.txt", oc_env, work / "openclaw-strict.log")
        check(code == 0 and (ws / "out.txt").exists(), "strict mode: the tool runs when Undenia accepts the declaration")

        cfg = openclaw_config(work, gw_port, token, {"endpoint": dead, "strict": True, "strictTimeoutMs": 1000})
        _, _, ws = run_openclaw(args.openclaw_bin, work, cfg, "DO:write:out.txt", oc_env, work / "openclaw-strict-down.log")
        check(not (ws / "out.txt").exists(), "strict mode: the tool is blocked when Undenia is down")

        time.sleep(3)  # gateway checkpoint (1 s)

    export = work / "export.jsonl"
    with export.open("wb") as out_file:
        subprocess.run([str(gateway_bin), "export", "--config", str(gw_cfg)], check=True, stdout=out_file, env=env)
    identity = json.loads(
        subprocess.run(
            [str(gateway_bin), "identity", "--config", str(gw_cfg)], check=True, capture_output=True, env=env
        ).stdout
    )
    keys = work / "keys.json"
    keys.write_text(
        json.dumps(
            {
                "v": 2,
                "sensors": {
                    identity["sensor"]: [{"key": identity["public_key"], "from_seq": 0, "until_seq": None}]
                },
            }
        )
    )

    rust = subprocess.run([str(verify_bin), str(export), "--keys", str(keys)], capture_output=True, text=True, check=False)
    print(rust.stdout.strip())
    check(rust.returncode == 0, "undenia-verify: intact")
    py = subprocess.run([*shlex.split(args.verify_py), str(export), "--keys", str(keys)], capture_output=True, text=True, check=False)
    print(py.stdout.strip() or py.stderr.strip())
    check(py.returncode == 0, "undenia-verify-py: intact")

    raw = export.read_bytes()
    must_not_leak = {
        "prompt": PROMPT_TEXT,
        "answer": ANSWER_TEXT,
        "file content": FILE_TEXT,
        "written content": WRITTEN_TEXT,
        "provider key": PROVIDER_KEY,
        "gateway token": token,
        "word from the prompt": "payroll",
        "name from the prompt": "alice",
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    events = [json.loads(line) for line in raw.splitlines()]
    events = [e for e in events if "kind" in e]
    declared = [e for e in events if e["data"].get("source") == "declared"]
    ours = [e for e in declared if e["data"].get("via", {}).get("name") == "openclaw"]
    kinds = [e["kind"] for e in ours]
    # One pair per model attempt (two runs reached Undenia); the attempt that
    # called a tool made two provider requests, counted in provider_calls.
    check(kinds.count("llm.request") == 2 and kinds.count("llm.response") == 2, "model attempts declared")
    check(
        sorted(e["data"].get("provider_calls") for e in ours if e["kind"] == "llm.response") == [2, 2],
        "provider requests counted per attempt",
    )
    check(kinds.count("mcp.call") == 2, "two tool calls declared (read, strict write)")
    check(kinds.count("mcp.result") == 2, "their results declared")
    check(all(e["agent"]["id"] == "openclaw-host" for e in ours), "events attributed to the gateway token")
    check(all(e["data"].get("declared_agent_id") == "main" for e in ours), "OpenClaw agent kept as declared_agent_id")
    requests = {e["data"]["request_id"] for e in ours if e["kind"] == "llm.request"}
    responses = {e["data"]["request_id"] for e in ours if e["kind"] == "llm.response"}
    check(requests == responses, "each declared model request has its response")
    calls = [e for e in ours if e["kind"] == "mcp.call"]
    check({e["data"]["tool"] for e in calls} == {"read", "write"}, "tool names declared")
    check(all(e["data"]["server"] == "openclaw:local" for e in calls), "built-in tools declared as openclaw:local")
    observed = [e for e in events if e["kind"].startswith("llm.") and e not in declared]
    check(len(observed) >= 6, "the gateway also recorded what left for the provider")
    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
