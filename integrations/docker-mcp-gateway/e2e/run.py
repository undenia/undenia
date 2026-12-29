# SPDX-License-Identifier: Apache-2.0
"""End-to-end check: MCP client → undenia-gateway → Docker MCP Gateway → a containerised server.

Runs the official Docker MCP Gateway image with one fake server, and the shipped
configurations:

* over HTTP (``config/gateway.yaml``): a tool that answers, one that fails, ten
  calls at the same time;
* over stdio (``config/mcp.json``): a tool that answers and one that fails;
* a refused gateway token, over HTTP and stdio, and Docker MCP Gateway stopped:
  no tool runs.

The journal is then exported and checked with ``undenia-verify`` and
``undenia-verify-py``, call by call, and searched for every argument, result
and token of the run.

Usage (from integrations/docker-mcp-gateway, after ``cargo build -p
undenia-gateway -p undenia-verify`` at the repository root; needs Docker)::

    uv sync --locked
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug --version tested

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import tempfile
from collections import Counter
from contextlib import AbstractAsyncContextManager
from pathlib import Path

from mcp import ClientSession

import docker_mcp
import harness
from docker_mcp import BROKEN, LOOKUP, DockerMcp, client

AGENT = "assistant-alice"
PARALLEL = 10


def check(condition: bool, message: str) -> None:
    print(("ok   " if condition else "FAIL ") + message, flush=True)
    if not condition:
        raise SystemExit(1)


async def refused(connection: AbstractAsyncContextManager[ClientSession]) -> bool:
    """Whether a tool call through ``connection`` fails."""
    try:
        async with asyncio.timeout(60), connection as session:
            return bool((await session.call_tool(LOOKUP, {"id": "CANARY-refused"})).isError)
    except Exception:  # any failure is a refusal
        return True


async def scenario(gw: harness.Gateway, upstream: DockerMcp, token: str) -> None:
    url = f"{gw.url}/mcp/docker"
    async with client(url, token) as session:
        names = {t.name for t in (await session.list_tools()).tools}
        check({LOOKUP, BROKEN} <= names, "HTTP: the tools carry the name of their server")
        ok = await session.call_tool(LOOKUP, {"id": "CANARY-http"})
        check(not ok.isError and "CANARY-http" in str(ok.content), "HTTP: a tool answers")
        check(
            bool((await session.call_tool(BROKEN, {"id": "CANARY-http"})).isError),
            "HTTP: a tool fails",
        )
        many = await asyncio.gather(
            *(session.call_tool(LOOKUP, {"id": f"CANARY-many-{i}"}) for i in range(PARALLEL))
        )
        check(
            all(f"CANARY-many-{i}" in str(r.content) for i, r in enumerate(many)),
            f"HTTP: {PARALLEL} calls at the same time",
        )

    command = upstream.command("-i")
    async with client(docker_mcp.stdio(gw.bins, gw.url, token, command)) as session:
        ok = await session.call_tool(LOOKUP, {"id": "CANARY-stdio"})
        check(not ok.isError and "CANARY-stdio" in str(ok.content), "stdio: a tool answers")
        check(
            bool((await session.call_tool(BROKEN, {"id": "CANARY-stdio"})).isError),
            "stdio: a tool fails",
        )

    check(await refused(client(url, "not-a-token")), "HTTP: a refused token stops the call")
    bad = docker_mcp.stdio(gw.bins, gw.url, "not-a-token", command)
    check(await refused(client(bad)), "stdio: a refused token stops the call")
    check("CANARY-refused" not in upstream.logs(), "no refused call reached Docker MCP Gateway")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--version", default="tested", help="lowest, tested or latest")
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()

    ref = docker_mcp.image(args.version)
    print(f"     {ref}")
    docker_mcp.build_server()
    docker_token = "docker-mcp-TEST-" + os.urandom(6).hex()
    work = Path(tempfile.mkdtemp(prefix="undenia-docker-mcp-"))
    with DockerMcp(ref, work, docker_token) as upstream:
        gw = harness.Gateway(
            args.bin_dir.resolve(), docker_mcp.mcp_block(upstream.port), docker_token
        )
        print(f"work directory: {gw.work}")
        token = gw.token(AGENT)
        with gw:
            asyncio.run(scenario(gw, upstream, token))
            upstream.__exit__()
            check(
                asyncio.run(refused(client(f"{gw.url}/mcp/docker", token))),
                "Docker MCP Gateway stopped: the call fails",
            )

    export = gw.export()
    rust, py, output = gw.verify(export)
    print(output.strip())
    check(rust, "undenia-verify: intact")
    check(py, "undenia-verify-py: intact")

    evts = harness.events(export)
    calls = [e for e in evts if e["kind"] == "mcp.call"]
    results = [e for e in evts if e["kind"] == "mcp.result"]
    if args.keep:
        for e in calls + results:
            print(e["kind"], e["data"])
    expected = [LOOKUP, BROKEN] + [LOOKUP] * PARALLEL + [LOOKUP, BROKEN, LOOKUP]
    check([e["data"]["tool"] for e in calls] == expected, f"{len(expected)} tool calls recorded")
    statuses = Counter(e["data"]["status"] for e in results)
    check(
        statuses == {"ok": PARALLEL + 2, "tool_error": 2, "upstream_error": 1},
        "with their result: two failed tools, one call to a stopped gateway",
    )
    check(all(e["data"]["server"] == "docker" for e in calls), "under the server docker")
    check(all(e["agent"]["id"] == AGENT for e in calls), "attributed to the gateway token")
    check(
        all(e["data"].get("source") != "declared" for e in calls),
        "observed by the gateway, not declared",
    )

    raw = export.read_bytes()
    must_not_leak = {
        "arguments": "CANARY-",
        "tool result": "SECRET-RESULT",
        "Docker MCP Gateway token": docker_token,
        "gateway token": token,
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    if not args.keep:
        gw.cleanup()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
