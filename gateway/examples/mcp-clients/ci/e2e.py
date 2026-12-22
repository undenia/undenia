# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the MCP client setups (#52).

For every client supported by ``undenia-gateway mcp-config``, the script asks
the gateway binary for the client's snippet, reads it the way the client does
(``client_configs.py``), then starts or reaches the server exactly as written
and calls tools with the official MCP Python SDK:

    MCP SDK client ──stdio──▶ undenia-gateway mcp-stdio ──▶ test_server.py (stdio)
                                      │ check + record
                                      ▼
    MCP SDK client ──HTTP──▶ undenia-gateway /mcp/<name> ──▶ test_server.py (HTTP)

Then it exports the gateway journal, verifies it with both verifiers
(``undenia-verify`` and ``undenia-verify-py``) and checks that each client's
calls are recorded and attributed to its token, that the policy denied the
forbidden tool, that token files rotate, that the wrapper fails closed when
the gateway is down, and that no argument, result or token leaked.

Usage (from gateway/examples/mcp-clients/ci, after
``cargo build -p undenia-gateway -p undenia-verify``)::

    uv sync --locked
    uv run --no-sync python e2e.py --bin-dir ../../../../target/debug
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client

import client_configs
from client_configs import HttpTarget, StdioLaunch

HERE = Path(__file__).resolve().parent
SERVER = HERE / "test_server.py"
# Every client of `mcp-config`; Claude Desktop's remote servers are connectors
# set in its user interface (a text guide, checked by the snapshots).
CLIENTS = [
    "claude-code",
    "claude-desktop",
    "codex",
    "gemini",
    "cursor",
    "vscode",
    "copilot",
    "cline",
    "continue",
    "goose",
    "opencode",
    "zed",
    "windsurf",
]
HTTP_CLIENTS = [c for c in CLIENTS if c != "claude-desktop"]
HELPER_CLIENTS = ["claude-code", "codex"]
ARG_MARK = "PAYROLL-MARK-0042"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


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


def wait_http(url: str, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(url, timeout=2).read()
        except urllib.error.HTTPError:
            return
        except OSError:
            time.sleep(0.3)
        else:
            return
    raise SystemExit(f"timeout waiting for {url}")


def result_text(result: Any) -> str:
    return " ".join(getattr(c, "text", "") for c in getattr(result, "content", []))


def is_error(result: Any) -> bool:
    return bool(getattr(result, "is_error", None) or getattr(result, "isError", None))


async def exercise(session: ClientSession, label: str, full: bool) -> None:
    """Calls the test tools through one client configuration."""
    await session.initialize()
    tools = {t.name for t in (await session.list_tools()).tools}
    check({"echo", "add", "fail", "drop_table"} <= tools, f"{label}: tools listed")
    r = await session.call_tool("echo", {"text": f"{ARG_MARK} {label}"})
    check(not is_error(r) and ARG_MARK in result_text(r), f"{label}: echo answered")
    if not full:
        return
    r = await session.call_tool("add", {"a": 20, "b": 22})
    check(not is_error(r) and "42" in result_text(r), f"{label}: add answered")
    r = await session.call_tool("fail", {"reason": ARG_MARK})
    check(is_error(r), f"{label}: tool error passed back")
    r = await session.call_tool("drop_table", {"name": "customers"})
    check(is_error(r) and "refused" in result_text(r), f"{label}: drop_table denied by the policy")


ERRLOG: list[Any] = []


def errlog() -> Any:
    return ERRLOG[0] if ERRLOG else sys.stderr


async def run_stdio(launch: StdioLaunch, label: str, full: bool = True) -> None:
    params = StdioServerParameters(command=launch.command, args=launch.args, env=launch.env)
    async with (
        stdio_client(params, errlog=errlog()) as (read, write),
        ClientSession(read, write) as session,
    ):
        await exercise(session, label, full)


async def run_http(target: HttpTarget, label: str) -> None:
    client = httpx2.AsyncClient(headers=target.headers, timeout=httpx2.Timeout(30, read=300))
    async with (
        client,
        streamable_http_client(target.url, http_client=client) as streams,
        ClientSession(streams[0], streams[1]) as session,
    ):
        await exercise(session, label, full=False)


async def refused_quickly(launch: StdioLaunch, label: str) -> None:
    params = StdioServerParameters(command=launch.command, args=launch.args, env=launch.env)
    async with (
        stdio_client(params, errlog=errlog()) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        started = time.monotonic()
        refused = False
        try:
            r = await session.call_tool("echo", {"text": ARG_MARK}, read_timeout_seconds=30)
            refused = is_error(r)
        except Exception:  # an MCP error response
            refused = True
        check(refused, f"{label}: call refused")
        check(time.monotonic() - started < 10, f"{label}: refused without hanging the client")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    work = Path(tempfile.mkdtemp(prefix="undenia-mcp-clients-e2e-"))
    print(f"work directory: {work}")
    ERRLOG.append((work / "stdio-servers.log").open("w"))
    gw_port, admin_port, http_port, dead_port = (free_port() for _ in range(4))
    gateway_url = f"http://127.0.0.1:{gw_port}"
    drop_marker = work / "drop_table-ran"

    def keygen() -> str:
        out = subprocess.run([str(gateway_bin), "keygen"], check=True, capture_output=True)
        return out.stdout.decode().strip()

    base_env = {k: v for k, v in os.environ.items() if not k.startswith("UNDENIA_")} | {
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    }
    gw_env = base_env | {
        "UNDENIA_GATEWAY_SIGNING_KEY": keygen(),
        "UNDENIA_GATEWAY_TOKEN_KEY": keygen(),
        "UNDENIA_GATEWAY_ADMIN_TOKEN": keygen() + keygen(),
    }
    names = [f"stdio-{c}" for c in CLIENTS] + [f"http-{c}" for c in HTTP_CLIENTS]
    names += ["stdio-rotation", "stdio-down"]
    servers_yaml = "".join(
        f"    - name: http-{c}\n      url: http://127.0.0.1:{http_port}/mcp\n" for c in HTTP_CLIENTS
    )
    policy_yaml = "".join(f'      {n}:\n        tools:\n          "drop_*": deny\n' for n in names)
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
mcp:
  servers:
{servers_yaml}  policy:
    version: 1
    default: allow
    servers:
{policy_yaml}recording:
  store_bodies: false
  checkpoint_every_secs: 1
sink:
  kind: none
"""
    )

    def token(agent: str, ttl: int = 3600) -> str:
        out = subprocess.run(
            [str(gateway_bin), "token", "-c", str(gw_cfg), "--agent", agent, "--ttl", str(ttl)],
            check=True,
            capture_output=True,
            env=gw_env,
        )
        return out.stdout.decode().strip()

    def write_token(path: Path, agent: str, ttl: int = 3600) -> None:
        subprocess.run(
            [str(gateway_bin), "token", "-c", str(gw_cfg), "--agent", agent]
            + ["--ttl", str(ttl), "--out", str(path)],
            check=True,
            env=gw_env,
        )

    def snippet(client: str, server: str, *extra: str, stdio: bool) -> str:
        cmd = [str(gateway_bin), "mcp-config", "--client", client, "--server", server]
        cmd += ["--gateway", gateway_url, "--bin", str(gateway_bin), *extra]
        if stdio:
            cmd += ["--", sys.executable, str(SERVER)]
        else:
            cmd += ["--config", str(gw_cfg)]
        out = subprocess.run(cmd, check=True, capture_output=True, env=gw_env, text=True)
        (work / "snippets").mkdir(exist_ok=True)
        (work / "snippets" / f"{client}-{server}.txt").write_text(out.stdout)
        return out.stdout

    tokens: dict[str, str] = {}
    server_env = base_env | {"E2E_DROP_MARKER": str(drop_marker)}
    with (
        process(
            [sys.executable, str(SERVER), "--http", str(http_port)],
            server_env,
            work / "http-server.log",
        ),
        process(
            [str(gateway_bin), "serve", "--config", str(gw_cfg)], gw_env, work / "gateway.log"
        ) as gw,
    ):
        wait_http(f"{gateway_url}/healthz")
        wait_http(f"http://127.0.0.1:{http_port}/mcp")

        for client in CLIENTS:
            tokens[client] = token(f"agent-{client}")
            client_env = server_env | {"UNDENIA_GATEWAY_TOKEN": tokens[client]}
            launch = client_configs.resolve(
                client,
                snippet(client, f"stdio-{client}", stdio=True),
                f"stdio-{client}",
                client_env,
                tokens[client],
            )
            assert isinstance(launch, StdioLaunch)
            asyncio.run(run_stdio(launch, f"{client} (stdio)"))
            if client in HTTP_CLIENTS:
                target = client_configs.resolve(
                    client,
                    snippet(client, f"http-{client}", stdio=False),
                    f"http-{client}",
                    client_env,
                    tokens[client],
                )
                assert isinstance(target, HttpTarget)
                asyncio.run(run_http(target, f"{client} (Streamable HTTP)"))

        # Token files: headers helpers (HTTP) and the stdio wrapper.
        token_file = work / "client-token"
        for client in HELPER_CLIENTS:
            write_token(token_file, f"helper-{client}")
            target = client_configs.resolve(
                client,
                snippet(client, f"http-{client}", "--token-file", str(token_file), stdio=False),
                f"http-{client}",
                server_env,
                "",
            )
            assert isinstance(target, HttpTarget)
            check(
                "UNDENIA_GATEWAY_TOKEN" not in json.dumps(target.headers),
                f"{client}: headers helper used",
            )
            asyncio.run(run_http(target, f"{client} (Streamable HTTP, token file)"))

        write_token(token_file, "rotation-before")
        launch = client_configs.resolve(
            "cursor",
            snippet("cursor", "stdio-rotation", "--token-file", str(token_file), stdio=True),
            "stdio-rotation",
            server_env,
            "",
        )
        assert isinstance(launch, StdioLaunch)
        check("UNDENIA_GATEWAY_TOKEN" not in launch.env, "token file: no token in the env")

        async def rotation() -> None:
            params = StdioServerParameters(command=launch.command, args=launch.args, env=launch.env)
            async with (
                stdio_client(params, errlog=errlog()) as (read, write),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                r = await session.call_tool("echo", {"text": "before"})
                check(not is_error(r), "rotation: call with the first token")
                write_token(token_file, "rotation-after")
                r = await session.call_tool("echo", {"text": "after"})
                check(not is_error(r), "rotation: same session, rotated token")

        asyncio.run(rotation())

        # Gateway unreachable: the wrapper refuses calls (fail closed).
        down = StdioLaunch(
            str(gateway_bin),
            ["mcp-stdio", "--server", "stdio-down", "--gateway", f"http://127.0.0.1:{dead_port}"]
            + ["--", sys.executable, str(SERVER)],
            {**client_configs._base(server_env), "UNDENIA_GATEWAY_TOKEN": token("agent-down")},
        )
        asyncio.run(refused_quickly(down, "gateway down"))

        # A wrong token is refused over HTTP.
        status = 0
        try:
            httpx2.post(
                f"{gateway_url}/mcp/http-cursor",
                headers={
                    "Authorization": "Bearer ugw1.e30.invalid",
                    "accept": "application/json, text/event-stream",
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                timeout=10,
            ).raise_for_status()
        except httpx2.HTTPStatusError as exc:
            status = exc.response.status_code
        check(status == 401, "HTTP: an invalid token is refused (401)")

        time.sleep(2.5)  # checkpoint
        gw.terminate()
        gw.wait(timeout=20)

    export = work / "export.jsonl"
    with export.open("wb") as out:
        subprocess.run(
            [str(gateway_bin), "export", "--config", str(gw_cfg)],
            check=True,
            stdout=out,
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
    check(ARG_MARK.encode() not in raw, "no tool argument or result in clear in the export")
    for client, t in tokens.items():
        check(t.encode() not in raw, f"{client}: token not in the export")
    check(not drop_marker.exists(), "the denied tool never ran")

    events = [json.loads(line) for line in raw.splitlines()]
    events = [e for e in events if "kind" in e]
    calls = [e for e in events if e["kind"] == "mcp.call"]
    results = [e for e in events if e["kind"] == "mcp.result"]

    def of(server: str, kind_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [e for e in kind_events if e["data"]["server"] == server]

    for client in CLIENTS:
        stdio_calls = of(f"stdio-{client}", calls)
        check(
            [e["data"]["tool"] for e in stdio_calls] == ["echo", "add", "fail", "drop_table"],
            f"{client}: stdio calls recorded",
        )
        check(
            all(e["agent"]["id"] == f"agent-{client}" for e in stdio_calls),
            f"{client}: stdio calls attributed to the client's token",
        )
        statuses = {e["data"]["tool"]: e["data"]["status"] for e in of(f"stdio-{client}", results)}
        check(
            statuses == {"echo": "ok", "add": "ok", "fail": "tool_error", "drop_table": "blocked"},
            f"{client}: results recorded ({statuses})",
        )
        if client in HTTP_CLIENTS:
            http_calls = of(f"http-{client}", calls)
            agents = sorted({e["agent"]["id"] for e in http_calls})
            expected = [f"agent-{client}"]
            if client in HELPER_CLIENTS:
                expected = sorted([*expected, f"helper-{client}"])
            check(agents == expected, f"{client}: HTTP calls recorded and attributed ({agents})")
    deny = [e for e in calls if e["data"]["tool"] == "drop_table"]
    check(all(e["data"]["policy"] == "deny" for e in deny), "policy decision recorded")
    check(
        [e["agent"]["id"] for e in of("stdio-rotation", calls)]
        == ["rotation-before", "rotation-after"],
        "rotation: calls attributed to the old then the new token",
    )
    check(of("stdio-down", calls) == [], "gateway down: nothing recorded, nothing ran")
    check(all("args_sha256" in e["data"] for e in calls), "arguments are recorded as hashes only")

    if not args.keep:
        shutil.rmtree(work)
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
