# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the Hermes Agent connector.

Starts, on loopback only:

    fake OpenAI provider ◀── undenia-gateway ◀── Hermes Agent (hermes chat -q)
                                   ▲                   │
                                   └─ TLS terminator ◀─┘ declared events (hermes-undenia)

Hermes sends its model calls through ``undenia-gateway`` (which records what
really leaves for the provider, signed with its own key) and the plugin declares
each model call and tool call to the same gateway (``POST /v1/declared``). A
second run with strict mode and Undenia unreachable checks that a tool call is
blocked. At the end the gateway journal is exported and checked with both
verifiers, and the script asserts that the declared events are there and that
no prompt, answer, file content or key leaked.

Usage (from integrations/hermes, after ``cargo build -p undenia-gateway -p undenia-verify``)::

    uv sync
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug

With Hermes 1.x installed from Git, run it with that environment's Python
instead (``HERMES_BIN`` points at its ``hermes`` command when needed).
Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.metadata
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
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tests"))

from fake_provider import ANSWER, _Handler  # type: ignore[import-not-found]  # noqa: E402
from hermes_runner import HermesHome  # type: ignore[import-not-found]  # noqa: E402

PROMPT_TEXT = "PROMPT-MARK-6620 summarise the payroll of alice"
FILE_TEXT = "FILE-MARK-3391 salary table of robert"
PROVIDER_KEY = "provider-key-TEST-0002"
PROFILE = "e2e-coder"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class KeyCheckingProvider(_Handler):
    """The tests' fake provider, refusing requests without the provider key."""

    def do_POST(self) -> None:  # noqa: N802 - http.server's name
        if self.headers.get("authorization") != f"Bearer {PROVIDER_KEY}":
            self._json(401, {"error": {"message": "bad key"}})
            return
        super().do_POST()


class TlsTerminator:
    """HTTPS on ``tls_port`` forwarded to plain HTTP on ``target_port`` (from the LiteLLM e2e).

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


def hermes_major() -> int:
    try:
        return int(importlib.metadata.version("hermes-agent").split(".")[0])
    except (importlib.metadata.PackageNotFoundError, ValueError):
        return 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    work = Path(tempfile.mkdtemp(prefix="undenia-hermes-e2e-"))
    print(f"work directory: {work}")

    provider_port, gw_port, admin_port, tls_port, dead_port = (free_port() for _ in range(5))
    provider = ThreadingHTTPServer(("127.0.0.1", provider_port), KeyCheckingProvider)
    provider.requests = []  # type: ignore[attr-defined]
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
                "hermes-host",
                "--name",
                "Hermes Agent host",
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

    secret_file = work / "notes.txt"
    secret_file.write_text(FILE_TEXT, encoding="utf-8")
    blocked_file = work / "must-not-exist.txt"
    base_url = f"http://127.0.0.1:{gw_port}/openai/v1"
    undenia_env = {
        "UNDENIA_ENDPOINT": f"https://localhost:{tls_port}",
        "UNDENIA_TOKEN": token,
        "UNDENIA_CA_FILE": str(cert),
    }
    # A Hermes 1.x gateway keeps the environment it started with: one home per setting.
    recorded_home = work / "user-recorded"
    strict_home = work / "user-strict"
    homes: list[tuple[Path, HermesHome]] = []

    def hermes_home(user: Path, profile: str | None) -> HermesHome:
        root = user / ".hermes"
        if hermes_major() >= 1:
            HermesHome(root, base_url=base_url, api_key=token).install_source_plugin()
        h = HermesHome(
            root / "profiles" / profile if profile else root, base_url=base_url, api_key=token
        )
        homes.append((user, h))
        return h

    with process([str(gateway_bin), "serve", "--config", str(gw_cfg)], env, work / "gateway.log"):
        wait_http(f"http://127.0.0.1:{gw_port}/")
        try:
            h = hermes_home(recorded_home, PROFILE)
            done = h.chat(
                f"{PROMPT_TEXT} [tool] {secret_file}",
                env={"HOME": str(recorded_home), **undenia_env},
            )
            print(done.stdout.strip()[-300:])
            check(
                done.returncode == 0 and ANSWER in done.stdout, "Hermes answers through the gateway"
            )

            strict = hermes_home(strict_home, None)
            done = strict.chat(
                f"{PROMPT_TEXT} [write] {blocked_file}",
                env={
                    "HOME": str(strict_home),
                    **undenia_env,
                    "UNDENIA_ENDPOINT": f"https://localhost:{dead_port}",
                    "UNDENIA_HERMES_STRICT": "true",
                    "UNDENIA_HERMES_STRICT_TIMEOUT": "1",
                },
            )
            check(done.returncode == 0, "strict mode: Hermes finishes the turn")
            check(not blocked_file.exists(), "strict mode: the tool call was blocked")
            time.sleep(4)  # connector flush (0.5 s) and gateway checkpoint (1 s)
        finally:
            for user, home in homes:
                home.stop({"HOME": str(user)})
        time.sleep(2)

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
        "word from the prompt": "payroll",
        "name from the prompt": "alice",
        "answer": ANSWER,
        "file content": FILE_TEXT,
        "name from the file": "robert",
        "file path": str(secret_file),
        "provider key": PROVIDER_KEY,
        "gateway token": token,
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    events = [json.loads(line) for line in raw.splitlines()]
    events = [e for e in events if "kind" in e]
    declared = [e for e in events if e["data"].get("source") == "declared"]
    hermes = [e for e in declared if e["data"].get("via", {}).get("name") == "hermes-agent"]
    kinds = [e["kind"] for e in hermes]
    check(
        kinds[:6]
        == ["llm.request", "llm.response", "mcp.call", "mcp.result", "llm.request", "llm.response"],
        f"declared events of the tool turn in order ({kinds[:6]})",
    )
    check(
        all(e["data"].get("declared_agent_id") == PROFILE for e in hermes),
        "agent named after the Hermes profile",
    )
    check(all(e["agent"]["id"] == "hermes-host" for e in hermes), "events attributed to the token")
    requests = [e["data"]["request_id"] for e in hermes if e["kind"] == "llm.request"]
    responses = [e["data"]["request_id"] for e in hermes if e["kind"] == "llm.response"]
    check(requests == responses, "each declared request has its response")
    call = next(e["data"] for e in hermes if e["kind"] == "mcp.call")
    result = next(e["data"] for e in hermes if e["kind"] == "mcp.result")
    check(
        (call["server"], call["tool"], result["status"]) == ("hermes:local", "read_file", "ok"),
        "tool call and result declared",
    )
    check(call["call_id"] == result["call_id"], "tool call and result share the call id")
    observed = [e for e in events if e["kind"].startswith("llm.") and e not in declared]
    check(len(observed) >= 4, "the gateway also recorded what left for the provider")
    check(
        not any(e["kind"] == "mcp.call" and e["data"].get("tool") == "write_file" for e in hermes),
        "the blocked tool call left no declared call (Undenia was down)",
    )
    if not args.keep:
        for path in sorted(work.rglob("*"), reverse=True):
            with contextlib.suppress(OSError):
                path.unlink() if path.is_file() or path.is_symlink() else path.rmdir()
        with contextlib.suppress(OSError):
            work.rmdir()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
