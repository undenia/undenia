# SPDX-License-Identifier: Apache-2.0
"""The real Docker MCP Gateway (official image) with one containerised fake server."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client

import harness

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "docker/mcp-gateway"
SERVER_IMAGE = "undenia-fake-mcp:e2e"
# With tool-name-prefix, a tool is named after its server.
LOOKUP, BROKEN = "records__lookup", "records__broken"

CATALOG = f"""registry:
  records:
    title: Records
    description: Records
    type: server
    image: {SERVER_IMAGE}
    tools: [{{name: lookup}}, {{name: broken}}]
"""


def image(which: str) -> str:
    """The image for ``lowest`` or ``tested`` (pinned by digest), or the newest release.

    The ``latest`` tag of the repository is not moved at every release, so the
    newest release is the highest ``vX.Y.Z`` tag.
    """
    for line in (ROOT / "e2e" / "docker-mcp-versions.txt").read_text().splitlines():
        if line.startswith(f"{which} "):
            _, version, digest = line.split()
            return f"{REPOSITORY}:v{version}@{digest}"
    if which != "latest":
        raise SystemExit(f"unknown version {which}")
    url = f"https://hub.docker.com/v2/repositories/{REPOSITORY}/tags?page_size=100"
    with urllib.request.urlopen(url, timeout=30) as response:
        names = [t["name"] for t in json.load(response)["results"]]
    versions = [tuple(map(int, m.groups())) for n in names if (m := VERSION.fullmatch(n))]
    return f"{REPOSITORY}:v" + ".".join(map(str, max(versions)))


VERSION = re.compile(r"v(\d+)\.(\d+)\.(\d+)")


def build_server() -> None:
    subprocess.run(
        ["docker", "build", "-q", "-t", SERVER_IMAGE, str(ROOT / "e2e" / "server")],
        check=True,
        stdout=subprocess.DEVNULL,
    )


class DockerMcp:
    """Docker MCP Gateway over HTTP, on loopback. Use as a context manager."""

    def __init__(self, ref: str, work: Path, token: str) -> None:
        self.ref, self.work, self.token = ref, work, token
        self.port = harness.free_port()
        self.name = f"undenia-docker-mcp-{os.getpid()}-{self.port}"
        home = work / "docker-home"
        (home / "mcp" / "catalogs").mkdir(parents=True)
        (home / "mcp" / "catalogs" / "e2e.yaml").write_text(CATALOG)
        (home / "config.json").write_text('{"features": {"tool-name-prefix": "enabled"}}')
        self.home = home

    def command(self, *docker_args: str) -> list[str]:
        """``docker run`` with the catalog; the arguments of the gateway are added after it."""
        docker = shutil.which("docker") or "docker"
        mounts = [
            "-v",
            "/var/run/docker.sock:/var/run/docker.sock",
            "-v",
            f"{self.home}:/root/.docker",
        ]
        gateway = ["--catalog", "e2e.yaml", "--servers", "records"]
        return [docker, "run", "--rm", *mounts, *docker_args, self.ref, *gateway]

    def __enter__(self) -> DockerMcp:
        run = self.command(
            "-d",
            "--name",
            self.name,
            "-p",
            f"127.0.0.1:{self.port}:8811",
            "-e",
            "MCP_GATEWAY_AUTH_TOKEN",
        )
        env = {**os.environ, "MCP_GATEWAY_AUTH_TOKEN": self.token}
        subprocess.run(
            [*run, "--transport", "streaming", "--port", "8811"],
            check=True,
            env=env,
            stdout=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=2).read()
            except urllib.error.HTTPError:
                time.sleep(0.3)
            except OSError:
                time.sleep(0.3)
            else:
                return self
        raise RuntimeError("Docker MCP Gateway did not start:\n" + self.logs())

    def logs(self) -> str:
        out = subprocess.run(
            ["docker", "logs", self.name], capture_output=True, text=True, check=False
        )
        return out.stdout + out.stderr

    def __exit__(self, *exc: object) -> None:
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, check=False)


def mcp_block(port: int) -> str:
    """The shipped ``config/gateway.yaml``, with the port of the test."""
    text = (ROOT / "config" / "gateway.yaml").read_text()
    assert ":8811/mcp" in text
    return text.replace("127.0.0.1:8811/mcp", f"127.0.0.1:{port}/mcp")


def stdio(bins: Path, gateway_url: str, token: str, command: list[str]) -> StdioServerParameters:
    """The shipped ``config/mcp.json``, with the gateway and the ``docker`` command of the test."""
    server = json.loads((ROOT / "config" / "mcp.json").read_text())["mcpServers"]["docker"]
    args = server["args"]
    cut = args.index("--")
    assert args[cut + 1 :] == ["docker", "mcp", "gateway", "run"]
    own = [gateway_url if a == "http://127.0.0.1:8787" else a for a in args[: cut + 1]]
    return StdioServerParameters(
        command=str(bins / server["command"]),
        args=[*own, *command],
        env={
            "PATH": os.environ["PATH"],
            "HOME": os.environ["HOME"],
            "UNDENIA_GATEWAY_TOKEN": token,
        },
    )


@asynccontextmanager
async def client(
    target: str | StdioServerParameters, token: str = ""
) -> AsyncIterator[ClientSession]:
    """An MCP client session over HTTP (a URL) or stdio (a command)."""
    if isinstance(target, str):
        headers = {"Authorization": f"Bearer {token}"}
        async with (
            streamablehttp_client(target, headers=headers) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield session
    else:
        async with (
            stdio_client(target) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield session
