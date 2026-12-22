# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the CrewAI connector.

Starts, on loopback only:

    fake OpenAI provider ◀── undenia-gateway ◀── CrewAI application (e2e/crew_app.py)
                                   ▲                   │
                                   └─ TLS terminator ◀─┘ declared events (crewai-undenia)

The CrewAI application sends its model calls through ``undenia-gateway``
(which records what really leaves for the provider) and declares every model
call and tool use with this connector to the same gateway (``POST
/v1/declared``). At the end the gateway journal is exported and checked with
both verifiers, and the script asserts that the declared events are there,
attributed to the application's gateway token with the crew agent as
``declared_agent_id``, and that no prompt, answer, tool argument or result,
provider key or token leaked. Strict mode is checked too: with Undenia
unreachable no model call leaves; with Undenia reachable each call is
declared before it runs and recorded once.

Usage (from integrations/crewai, after ``cargo build -p undenia-gateway -p undenia-verify``)::

    uv sync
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
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tests"))

from fake_provider import ANSWER_TEXT, TOOL_ARG_TEXT, fake_provider  # type: ignore[import-not-found]  # noqa: E402

PROMPT_TEXT = "PROMPT-MARK-7731 summarise the payroll of alice"
RESULT_MARK = "RESULT-MARK-5521"
PROVIDER_KEY = "provider-key-TEST-0001"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    work = Path(tempfile.mkdtemp(prefix="crewai-undenia-e2e-"))
    print(f"work directory: {work}")

    gw_port, admin_port, tls_port = (free_port() for _ in range(3))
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

    with fake_provider() as provider:
        env = {
            **os.environ,
            "UNDENIA_GATEWAY_SIGNING_KEY": keygen(),
            "UNDENIA_GATEWAY_TOKEN_KEY": keygen(),
            "UNDENIA_GATEWAY_ADMIN_TOKEN": keygen() + keygen(),
            "FAKE_PROVIDER_KEY": PROVIDER_KEY,
        }
        provider_root = provider.base_url.removesuffix("/v1")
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
    base_url: {provider_root}
    api_key: {{ env: FAKE_PROVIDER_KEY }}
recording:
  store_bodies: false
  checkpoint_every_secs: 1
sink:
  kind: none
"""
        )
        token_cmd = [
            str(gateway_bin), "token", "--config", str(gw_cfg), "--agent", "crewai-app",
            "--name", "CrewAI application", "--ttl", "3600",
        ]  # fmt: skip
        token = subprocess.run(token_cmd, check=True, capture_output=True, env=env)
        gateway_token = token.stdout.decode().strip()

        app_env = {
            **os.environ,
            "E2E_GATEWAY_BASE_URL": f"http://127.0.0.1:{gw_port}/openai/v1",
            "E2E_GATEWAY_TOKEN": gateway_token,
            "E2E_PROMPT": PROMPT_TEXT,
            "E2E_RESULT_MARK": RESULT_MARK,
            "UNDENIA_ENDPOINT": f"https://localhost:{tls_port}",
            "UNDENIA_TOKEN": gateway_token,
            "UNDENIA_CA_FILE": str(cert),
        }
        gateway_log = (work / "gateway.log").open("wb")
        gateway = subprocess.Popen(
            [str(gateway_bin), "serve", "--config", str(gw_cfg)],
            env=env,
            stdout=gateway_log,
            stderr=subprocess.STDOUT,
        )

        def run_app(mode: str, environ: dict[str, str]) -> subprocess.CompletedProcess[str]:
            done = subprocess.run(
                [sys.executable, str(HERE / "crew_app.py"), mode],
                env=environ,
                capture_output=True,
                text=True,
                timeout=600,
                check=False,
            )
            print(done.stdout.strip()[-2000:])
            if done.returncode != 0:
                print(done.stderr[-4000:])
            return done

        try:
            wait_http(f"http://127.0.0.1:{gw_port}/")
            app = run_app("default", app_env)
            check(app.returncode == 0, "the CrewAI application ran and the connector flushed")
            check(ANSWER_TEXT in app.stdout, "crews answered through undenia-gateway")
            check(len(provider.requests) >= 4, "the provider was reached through the gateway")

            # Strict mode, Undenia unreachable: no model call may leave.
            before = len(provider.requests)
            down = run_app(
                "strict-down",
                {**app_env, "UNDENIA_CREWAI_STRICT": "true",
                 "UNDENIA_ENDPOINT": f"https://localhost:{free_port()}"},
            )  # fmt: skip
            check(down.returncode == 0, "strict mode, Undenia down: the crew was refused")
            check(len(provider.requests) == before, "strict mode, Undenia down: no model call left")

            # Strict mode, Undenia reachable: the crew runs, each call recorded once.
            up = run_app("strict-up", {**app_env, "UNDENIA_CREWAI_STRICT": "true"})
            check(up.returncode == 0, "strict mode, Undenia up: the crew ran")
            check(ANSWER_TEXT in up.stdout, "strict mode, Undenia up: the crew answered")
            check(len(provider.requests) == before + 2, "strict mode: two model calls left")
            time.sleep(3)  # gateway checkpoint (1 s)
        finally:
            gateway.terminate()
            gateway.wait(timeout=20)
            gateway_log.close()

    export = work / "export.jsonl"
    with export.open("wb") as out:
        subprocess.run(
            [str(gateway_bin), "export", "--config", str(gw_cfg)], check=True, stdout=out, env=env
        )
    identity_cmd = [str(gateway_bin), "identity", "--config", str(gw_cfg)]
    identity = json.loads(
        subprocess.run(identity_cmd, check=True, capture_output=True, env=env).stdout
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
        "answer": ANSWER_TEXT,
        "tool argument": TOOL_ARG_TEXT,
        "tool result": RESULT_MARK,
        "MCP tool result": "MCP-RESULT-MARK",
        "provider key": PROVIDER_KEY,
        "gateway token": gateway_token,
        "word from the prompt": "payroll",
        "name from the backstory": "alice",
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    events = [json.loads(line) for line in raw.splitlines()]
    events = [e for e in events if "kind" in e]
    declared = [e for e in events if e["data"].get("source") == "declared"]
    crewai_events = [e for e in declared if e["data"].get("via", {}).get("name") == "crewai"]

    def of(crew: str) -> list[dict[str, Any]]:
        return [e for e in crewai_events if e["data"].get("declared_agent_id") == crew]

    def in_call_order(evs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # The two events of a call are adjacent; pairs of calls that end at the
        # same moment may come in either order (CrewAI runs handlers
        # concurrently): sort pairs by their start time.
        pairs = [evs[i : i + 2] for i in range(0, len(evs), 2)]
        pairs.sort(key=lambda p: p[0]["data"].get("started_at", ""))
        return [e for pair in pairs for e in pair]

    audit = in_call_order(of("audit-crew/Researcher"))
    check(
        [e["kind"] for e in audit]
        == ["llm.request", "llm.response", "mcp.call", "mcp.result", "llm.request", "llm.response"],
        "audit-crew: two model calls and one tool use, in order",
    )
    check(
        all(e["agent"]["id"] == "crewai-app" for e in crewai_events),
        "events attributed to the application's gateway token",
    )
    check(all(e["data"].get("task") == "count-task" for e in audit), "task name kept")
    tool_events = [e for e in audit if e["kind"].startswith("mcp.")]
    check(
        all(e["data"]["server"] == "crewai:local" and e["data"]["tool"] == "word_count"
            for e in tool_events),
        "local tool declared as crewai:local",
    )  # fmt: skip
    mcp = [e for e in of("mcp-crew/Researcher") if e["kind"].startswith("mcp.")]
    check(
        len(mcp) == 2 and all(e["data"]["tool"] == "echo_words" for e in mcp),
        "MCP tool declared with its own name",
    )
    check(
        all(e["data"]["server"].endswith("mcp_server.py") for e in mcp),
        "MCP tool declared with its server",
    )
    failing = [e for e in of("failing-crew/Researcher") if e["kind"] == "llm.response"]
    check(
        bool(failing) and all(e["data"].get("error_code") == "400" for e in failing),
        "failed model calls declared with their code",
    )
    observed = [e for e in events if e["kind"].startswith("llm.") and e not in declared]
    check(len(observed) >= 8, "the gateway also recorded what left for the provider")

    check(not of("strict-down-crew/Researcher"), "strict mode, Undenia down: nothing declared")
    strict = of("strict-crew/Researcher")
    kinds = sorted(e["kind"] for e in strict)
    check(
        kinds == sorted(["llm.request", "llm.response"] * 2 + ["mcp.call", "mcp.result"]),
        "strict mode: each model call and tool use declared exactly once",
    )
    check(
        all(e["data"].get("declared_before_call") is True for e in strict),
        "strict mode: calls declared before they ran",
    )
    ids = [e["data"].get("request_id") or e["data"].get("call_id") for e in strict]
    check(all(ids.count(i) == 2 for i in ids), "strict mode: each response names its request")
    for i in set(ids):
        first = next(
            e["kind"]
            for e in strict
            if i in (e["data"].get("request_id"), e["data"].get("call_id"))
        )
        check(first in {"llm.request", "mcp.call"}, "strict mode: request chained before response")
    if not args.keep:
        for path in sorted(work.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        work.rmdir()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
