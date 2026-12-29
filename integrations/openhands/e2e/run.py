# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the OpenHands connector.

Starts, on loopback only:

    fake OpenAI provider ◀── undenia-gateway ◀── OpenHands agent (model calls)
                                   ▲                   │
                                   └─ TLS terminator ◀─┘ declared events (openhands-undenia)

A real OpenHands conversation (software agent SDK, terminal and file editor
tools of openhands-tools, a stdio MCP server) runs in a temporary workspace.
Its model calls go through ``undenia-gateway``, which records what really
leaves for the provider; the connector declares each model call, action and
observation to the same gateway (``POST /v1/declared``). At the end the
gateway journal is exported and checked with both verifiers, and the script
asserts that the declared events are there and that no prompt, output or key
leaked.

Usage (from integrations/openhands, after ``cargo build -p undenia-gateway -p undenia-verify``)::

    uv sync
    uv pip install "openhands-sdk==<version>" "openhands-tools==<version>"
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")

PROMPT_TEXT = "PROMPT-MARK-7731 fix the payroll export of alice"
OUTPUT_TEXT = "OUTPUT-MARK-2208"
FILE_TEXT = "FILE-MARK-9034 salary table"
ANSWER_TEXT = "ANSWER-MARK-4410"
PROVIDER_KEY = "provider-key-TEST-0001"
MCP_SERVER = Path(__file__).resolve().parent.parent / "tests" / "mcp_server.py"


def tool_call(call_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


SCRIPT: list[dict[str, Any] | int] = []


class FakeOpenAI(BaseHTTPRequestHandler):
    """Plays SCRIPT, one assistant message per request."""

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        if self.headers.get("authorization") != f"Bearer {PROVIDER_KEY}":
            self._send(401, {"error": {"message": "bad key"}})
            return
        entry = SCRIPT.pop(0) if SCRIPT else {"content": ANSWER_TEXT}
        if isinstance(entry, int):
            self._send(entry, {"error": {"message": "scripted failure"}})
            return
        self._send(
            200,
            {
                "id": f"chatcmpl-e2e-{len(SCRIPT)}",
                "object": "chat.completion",
                "created": 1798000000,
                "model": request.get("model", "m"),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": None, **entry},
                        "finish_reason": "tool_calls" if entry.get("tool_calls") else "stop",
                    }
                ],
                "usage": {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14},
            },
        )

    def _send(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def free_ports(count: int) -> list[int]:
    """``count`` different ports: each one is held until all are chosen."""
    held = [socket.create_server(("127.0.0.1", 0)) for _ in range(count)]
    ports = [int(s.getsockname()[1]) for s in held]
    for s in held:
        s.close()
    return ports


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


def run_conversation(gw_port: int, token: str, workspace: Path, conversation_id: uuid.UUID) -> None:
    """One OpenHands conversation, model calls through the gateway."""
    from openhands.sdk import LLM, Agent, Conversation
    from openhands.sdk.tool import Tool
    from openhands.tools.file_editor import FileEditorTool
    from openhands.tools.terminal import TerminalTool
    from pydantic import SecretStr

    SCRIPT.extend(
        [
            {"tool_calls": [tool_call("c1", "terminal", {"command": f"echo {OUTPUT_TEXT}"})]},
            {
                "tool_calls": [
                    tool_call(
                        "c2",
                        "file_editor",
                        {
                            "command": "create",
                            "path": str(workspace / "t.txt"),
                            "file_text": FILE_TEXT,
                        },
                    )
                ]
            },
            {"tool_calls": [tool_call("c3", "lookup", {"key": "k1"})]},
            {"tool_calls": [tool_call("c4", "finish", {"message": ANSWER_TEXT})]},
        ]
    )
    llm = LLM(
        model="openai/gpt-test",
        base_url=f"http://127.0.0.1:{gw_port}/openai/v1",
        api_key=SecretStr(token),
        usage_id="agent",
        num_retries=0,
    )
    servers = {"notes": {"command": sys.executable, "args": [str(MCP_SERVER)]}}
    tools = [Tool(name=TerminalTool.name), Tool(name=FileEditorTool.name)]
    try:
        agent = Agent(llm=llm, tools=tools, mcp_config=servers)
    except ValueError:
        agent = Agent(llm=llm, tools=tools, mcp_config={"mcpServers": servers})
    conversation = Conversation(
        agent=agent, workspace=str(workspace), visualizer=None, conversation_id=conversation_id
    )
    try:
        conversation.send_message(PROMPT_TEXT)
        conversation.run()
    finally:
        conversation.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    work = Path(tempfile.mkdtemp(prefix="undenia-openhands-e2e-"))
    print(f"work directory: {work}")

    provider_port, gw_port, admin_port, tls_port = free_ports(4)
    provider = ThreadingHTTPServer(("127.0.0.1", provider_port), FakeOpenAI)
    threading.Thread(target=provider.serve_forever, daemon=True).start()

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
            [
                str(gateway_bin),
                "token",
                "--config",
                str(gw_cfg),
                "--agent",
                "openhands-runner",
                "--name",
                "OpenHands runner",
                "--ttl",
                "3600",
            ],
            check=True,
            stdout=subprocess.PIPE,
            env=env,
        )
        .stdout.decode()
        .strip()
    )
    workspace = work / "workspace"
    workspace.mkdir()
    conversation_id = uuid.uuid4()

    with process([str(gateway_bin), "serve", "--config", str(gw_cfg)], env, work / "gateway.log"):
        wait_http(f"http://127.0.0.1:{gw_port}/")
        os.environ["UNDENIA_CA_FILE"] = str(cert)
        import openhands.tools.file_editor
        import openhands.tools.terminal  # noqa: F401

        import openhands_undenia

        errors: list[str] = []
        # Strict mode: each action is declared to the gateway, over TLS,
        # before it runs.
        recorder = openhands_undenia.instrument(
            f"https://localhost:{tls_port}", token=token, on_error=errors.append, strict=True
        )
        run_conversation(gw_port, token, workspace, conversation_id)
        check(
            (workspace / "t.txt").read_text() == FILE_TEXT, "the file editor really wrote the file"
        )
        time.sleep(1.5)  # LiteLLM logs model calls in a background thread
        check(recorder.flush(10.0), "connector queues flushed")
        stats = recorder.stats
        llm_stats = recorder.llm_logger.stats
        print(f"recorder: {stats}\nllm logger: {llm_stats}")
        check(stats.errors == 0 and llm_stats.errors == 0, f"no connector error ({errors})")
        check(
            stats.strict_declared == 3 and stats.strict_refused == 0,
            "strict mode: terminal, file editor and MCP tool declared before they ran",
        )
        check(openhands_undenia.uninstrument(10.0), "connector closed")
        time.sleep(3)  # gateway checkpoint (1 s)

    export = work / "export.jsonl"
    with export.open("wb") as out:
        subprocess.run(
            [str(gateway_bin), "export", "--config", str(gw_cfg)], check=True, stdout=out, env=env
        )
    identity = json.loads(
        subprocess.run(
            [str(gateway_bin), "identity", "--config", str(gw_cfg)],
            check=True,
            capture_output=True,
            env=env,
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
    must_not_leak = {
        "prompt": PROMPT_TEXT,
        "command output": OUTPUT_TEXT,
        "file content": FILE_TEXT,
        "final answer": ANSWER_TEXT,
        "MCP result": "MCP-RESULT-MARK",
        "provider key": PROVIDER_KEY,
        "gateway token": token,
        "word from the prompt": "payroll",
        "name from the prompt": "alice",
        "workspace path": str(workspace),
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    events = [json.loads(line) for line in raw.splitlines()]
    events = [e for e in events if "kind" in e]
    declared = [e for e in events if e["data"].get("source") == "declared"]
    cid = str(conversation_id)
    tool_events = [e for e in declared if e["data"].get("via", {}).get("name") == "openhands"]
    llm_events = [e for e in declared if e["data"].get("via", {}).get("name") == "litellm"]
    calls = [e for e in tool_events if e["kind"] == "mcp.call"]
    results = [e for e in tool_events if e["kind"] == "mcp.result"]
    check(
        [e["data"]["tool"] for e in calls] == ["terminal", "file_editor", "lookup", "finish"],
        "one declared mcp.call per action",
    )
    check(len(results) == 4, "one declared mcp.result per observation")
    check(
        {e["data"]["call_id"] for e in calls} == {e["data"]["call_id"] for e in results},
        "each action has its observation",
    )
    check(
        all(
            e["data"]["server"]
            == ("notes" if e["data"]["tool"] == "lookup" else "openhands:runtime")
            for e in tool_events
        ),
        "server is the MCP server for the MCP tool, openhands:runtime for the others",
    )
    gated = sorted(e["data"]["tool"] for e in calls if e["data"].get("declared_before_call"))
    check(gated == ["file_editor", "lookup", "terminal"], "strict mode: actions gated, once each")
    terminal = next(e for e in results if e["data"]["tool"] == "terminal")
    check(terminal["data"].get("exit_code") == 0, "terminal exit code recorded")
    lookup = next(e for e in calls if e["data"]["tool"] == "lookup")
    check(lookup["data"].get("tool_kind") == "mcp", "MCP tool call marked as such")
    requests = [e for e in llm_events if e["kind"] == "llm.request"]
    responses = [e for e in llm_events if e["kind"] == "llm.response"]
    check(len(requests) == 4 and len(responses) == 4, "4 declared model call pairs")
    mine = tool_events + llm_events
    check(
        all(e["data"].get("declared_agent_id") == cid for e in mine),
        "every declared event names the conversation as declared agent",
    )
    check(
        all(e["agent"]["id"] == "openhands-runner" for e in mine),
        "events attributed to the runner's gateway token",
    )
    observed = [e for e in events if e["kind"].startswith("llm.") and e not in declared]
    check(len(observed) >= 8, "the gateway also recorded what left for the provider")
    if not args.keep:
        for path in sorted(work.rglob("*"), reverse=True):
            path.unlink() if path.is_file() or path.is_symlink() else path.rmdir()
        work.rmdir()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
