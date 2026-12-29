# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the ContextForge connector (#76).

Starts, on loopback only:

    client ──▶ ContextForge with UndeniaPlugin ──▶ MCP server
                          │
    undenia-gateway ◀── TLS terminator ◀── declared events (POST /v1/declared)

A real ContextForge declares every tool call to ``undenia-gateway`` over HTTPS
with a gateway token, configured from ``UNDENIA_*`` environment variables. A
second one runs in strict mode, first with Undenia reachable, then without:
the call must be refused and must not reach the MCP server. At the end the
gateway journal is exported and checked with both verifiers, and the script
asserts that the declared events are there, attributed to the token's agent,
and that no argument, result, user or token leaked.

Usage, from integrations/contextforge, after
``cargo build -p undenia-gateway -p undenia-verify`` at the repository root::

    uv sync
    uv run python e2e/run.py --bin-dir ../../target/debug

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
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
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from tests.gateway import USER, contextforge  # noqa: E402
from tests.mcp_server import ERROR_TEXT, RESULT_TEXT  # noqa: E402

EXAMPLE = HERE.parent / "examples" / "plugins.yaml"
ARGUMENT = "ARG-MARK-7781 what does erin earn"
LOOKUP = "payroll-payroll-lookup"


def free_ports(count: int) -> list[int]:
    """Distinct free loopback ports (all held open together, so none repeats)."""
    socks = [socket.socket() for _ in range(count)]
    try:
        for s in socks:
            s.bind(("127.0.0.1", 0))
        return [int(s.getsockname()[1]) for s in socks]
    finally:
        for s in socks:
            s.close()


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
        try:
            up_reader, up_writer = await asyncio.open_connection("127.0.0.1", self.target_port)
        except OSError:  # undenia-gateway is stopped, on purpose
            writer.close()
            return
        await asyncio.gather(self._pipe(reader, up_writer), self._pipe(up_reader, writer))

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(
            asyncio.start_server(self._handle, "127.0.0.1", self.tls_port, ssl=self.ctx)
        )
        self.loop.run_forever()

    def start(self) -> None:
        self.thread.start()


def wait_http(url: str, timeout: float = 60.0, log: Path | None = None) -> None:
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
    if log is not None and log.exists():
        print(log.read_text(errors="replace")[-4000:])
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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    work = Path(tempfile.mkdtemp(prefix="undenia-contextforge-e2e-"))
    print(f"work directory: {work}")

    gw_port, admin_port, tls_port, closed_port = free_ports(4)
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
        "UNUSED_PROVIDER_KEY": "unused-provider-key",
    }
    gw_cfg = work / "gateway.yaml"
    # The gateway needs one upstream; ContextForge does not go through it.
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
    base_url: http://127.0.0.1:{closed_port}
    api_key: {{ env: UNUSED_PROVIDER_KEY }}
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
                "contextforge-prod",
                "--name",
                "ContextForge",
                "--ttl",
                "3600",
            ],
            check=True,
            capture_output=True,
            env=env,
        )
        .stdout.decode()
        .strip()
    )

    undenia = {
        "UNDENIA_ENDPOINT": f"https://localhost:{tls_port}",
        "UNDENIA_TOKEN": token,
        "UNDENIA_CA_FILE": str(cert),
    }
    strict_config = work / "strict.yaml"
    strict_config.write_text(EXAMPLE.read_text().replace("strict: false", "strict: true"))
    strict_env = {**undenia, "PLUGINS_FAIL_ON_PLUGIN_ERROR": "true"}

    gateway_args = [str(gateway_bin), "serve", "--config", str(gw_cfg)]
    with contextforge(work / "strict", strict_config, strict_env) as strict:
        with process(gateway_args, env, work / "gateway.log"):
            wait_http(f"http://127.0.0.1:{gw_port}/", log=work / "gateway.log")
            with contextforge(work / "plain", EXAMPLE, undenia) as cf:
                ok = cf.call(LOOKUP, {"query": ARGUMENT})
                check(RESULT_TEXT in json.dumps(ok), "the tool answers through ContextForge")
                failed = cf.call("payroll-broken-tool", {"query": ARGUMENT})
                check(failed["result"]["isError"] is True, "a failed tool call is reported")
            # ContextForge stopped: its shutdown sent what was queued.
            up = strict.call(LOOKUP, {"query": ARGUMENT})
            check(RESULT_TEXT in json.dumps(up), "strict mode with Undenia up: the tool ran")
            time.sleep(3)  # send queue (0.5 s), gateway checkpoint (1 s)
        down = strict.call(LOOKUP, {"query": ARGUMENT})
        check("UNDENIA_NOT_RECORDED" in json.dumps(down), "strict mode with Undenia down: refused")
        check(strict.runs() == ["payroll_lookup"], "the refused call never reached the server")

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
        "tool arguments": ARGUMENT,
        "tool result": RESULT_TEXT,
        "tool error": ERROR_TEXT,
        "user": USER,
        "ContextForge token": "eyJ",
        "gateway token": token,
        "words from the arguments": "what does erin",
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    events = [json.loads(line) for line in raw.splitlines()]
    ours: list[dict[str, Any]] = [
        e for e in events if e.get("data", {}).get("via", {}).get("name") == "contextforge"
    ]
    check(
        [e["kind"] for e in ours] == ["mcp.call", "mcp.result"] * 3,
        "three calls and their results are in the chain",
    )
    data = [e["data"] for e in ours]
    check(all(d["source"] == "declared" for d in data), "marked as declared")
    check(
        all(e["agent"]["id"] == "contextforge-prod" for e in ours),
        "events attributed to ContextForge's gateway token",
    )
    check(
        {d["declared_agent_id"] for d in data} == {"contextforge"},
        "the configured agent id kept as declared_agent_id",
    )
    check(
        all(data[i]["call_id"] == data[i + 1]["call_id"] for i in (0, 2, 4)),
        "each call paired with its result",
    )
    check([d["status"] for d in data[1::2]] == ["ok", "error", "ok"], "statuses recorded")
    check(data[4]["declared_before_call"] is True, "strict declaration sent before the call")
    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
