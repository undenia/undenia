# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the Haystack connector (#82).

Starts, on loopback only:

    fake OpenAI API ◀── DSPy programs with UndeniaCallback (this process)
                                   │
    undenia-gateway ◀── TLS terminator ◀── declared events (POST /v1/declared)

The connector is turned on with ``dspy_undenia.enable()`` and the
``UNDENIA_*`` environment variables, as in an application. At the end the
gateway journal is exported and checked with both verifiers, and the script
asserts that the declared events are there, attributed to the token's agent,
and that no prompt, answer, argument, result or key leaked.

Usage, from integrations/haystack, after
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
os.environ["DSPY_CACHEDIR"] = tempfile.mkdtemp(prefix="undenia-dspy-cache-")

import dspy  # noqa: E402
from tests import scenarios  # noqa: E402
from tests.fake_openai import (  # noqa: E402
    ANSWER_TEXT,
    ERROR_TEXT,
    FAKE_KEY,
    TOOL_ARG_VALUE,
    Handler,
    serve,
)

import dspy_undenia  # noqa: E402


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


def attempt(run: Any) -> str:
    """The answer of a scenario, or the name of what it raised."""
    try:
        return str(run())
    except Exception as exc:
        return type(exc).__name__


def run_dspy(url: str) -> dict[str, Any]:
    """Run the scenarios with the connector on."""
    outcome: dict[str, Any] = {}
    callback = dspy_undenia.enable()  # UNDENIA_ENDPOINT, UNDENIA_TOKEN, UNDENIA_CA_FILE
    dspy.configure(lm=scenarios.lm(url, cache=True))
    outcome["plain"] = attempt(lambda: scenarios.ask(scenarios.PayrollReview()))
    outcome["cached"] = attempt(lambda: scenarios.ask(scenarios.PayrollReview()))
    outcome["provider_calls"] = len(Handler.seen)
    outcome["agent"] = attempt(lambda: scenarios.ask(scenarios.agent()))
    outcome["failed"] = attempt(lambda: scenarios.lm(url, model="openai/fails")("hi"))
    outcome["broken"] = attempt(lambda: dspy.Tool(scenarios.broken)(query="robert"))
    outcome["flushed"] = callback.flush(10.0)
    outcome["stats"] = vars(callback.stats)
    dspy_undenia.disable()
    return outcome


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    work = Path(tempfile.mkdtemp(prefix="undenia-dspy-e2e-"))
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
    # The gateway needs one upstream; DSPy's model traffic does not go through it.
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
                "dspy-app",
                "--name",
                "DSPy application",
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

    # The connector reads these, as an application would.
    os.environ["UNDENIA_ENDPOINT"] = f"https://localhost:{tls_port}"
    os.environ["UNDENIA_TOKEN"] = token
    os.environ["UNDENIA_CA_FILE"] = str(cert)

    with (
        serve() as openai_url,
        process([str(gateway_bin), "serve", "--config", str(gw_cfg)], env, work / "gateway.log"),
    ):
        wait_http(f"http://127.0.0.1:{gw_port}/", log=work / "gateway.log")
        outcome = run_dspy(openai_url)
        print(json.dumps({k: v for k, v in outcome.items() if not k.endswith("stats")}))
        for turn in ("plain", "cached", "agent"):
            check(outcome[turn].strip() == ANSWER_TEXT, f"{turn} run answers")
        check(outcome["provider_calls"] == 1, "second run answered by DSPy's cache")
        check(outcome["failed"] == "LMInvalidRequestError", "provider error reaches the program")
        check(outcome["broken"] == "ValueError", "tool error reaches the program")
        check(outcome["flushed"] is True, "connector flushed every event")
        stats = outcome["stats"]
        check(stats["errors"] == 0 and stats["rejected"] == 0, "no connector error, no rejection")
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
        "prompt": scenarios.PROMPT_TEXT,
        "system prompt": scenarios.SYSTEM_TEXT,
        "answer": ANSWER_TEXT,
        "tool arguments": TOOL_ARG_VALUE,
        "tool result": scenarios.RESULT_TEXT,
        "tool error": scenarios.TOOL_ERROR_TEXT,
        "provider error message": ERROR_TEXT,
        "OpenAI key": FAKE_KEY,
        "gateway token": token,
        "name from the prompt": "robert",
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    events = [json.loads(line) for line in raw.splitlines()]
    events = [e for e in events if "kind" in e]
    declared = [e for e in events if e["data"].get("source") == "declared"]
    ours = [e for e in declared if e["data"].get("via", {}).get("name") == "dspy"]
    check(len(ours) > 0, "declared events from the connector are in the chain")
    check(
        all(e["agent"]["id"] == "dspy-app" for e in ours),
        "events attributed to the application's gateway token",
    )
    check(
        {e["data"].get("declared_agent_id") for e in ours} == {"PayrollReview", "ReAct", "dspy"},
        "the outermost module's class kept as declared_agent_id",
    )

    def of(kind: str) -> list[dict[str, Any]]:
        return [e for e in ours if e["kind"] == kind]

    # plain 1 + cached 1 + agent 2 + failed 1 model calls; lookup, submit and broken.
    check(len(of("llm.request")) == 5, "5 model calls declared")
    check(len(of("llm.response")) == 5, "5 model responses declared")
    check(len(of("mcp.call")) == 3 and len(of("mcp.result")) == 3, "3 tool calls declared")
    check(
        {(e["data"]["server"], e["data"]["tool"]) for e in of("mcp.call")}
        == {("dspy:local", name) for name in ("lookup", "submit", "broken")},
        "tools declared as mcp.call on dspy:local",
    )
    check(
        {e["data"]["request_id"] for e in of("llm.request")}
        == {e["data"]["request_id"] for e in of("llm.response")},
        "each declared request has its response",
    )
    check(
        {e["data"]["call_id"] for e in of("mcp.call")}
        == {e["data"]["call_id"] for e in of("mcp.result")},
        "each declared tool call has its result",
    )
    cached = [e["data"] for e in of("llm.response") if e["data"].get("cached")]
    check(len(cached) == 1 and cached[0]["tokens_out"] == 0, "cached answer declared as cached")
    failed = [e["data"]["error"] for e in ours if e["data"].get("error")]
    check(
        sorted(failed) == ["LMInvalidRequestError", "ValueError"],
        "failures declared with the error's class name",
    )
    if not args.keep:
        for path in sorted(work.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        work.rmdir()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
