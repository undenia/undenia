# SPDX-License-Identifier: Apache-2.0
"""Run the real Letta Code, headless, set up as the guide says.

``LETTA_BIN`` is the path of the ``letta`` command (else the one on ``PATH``);
``install_letta.sh`` installs one. Agents are kept on this machine (``local``
backend): no Letta account, no call to Letta's servers.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import fake_mcp

KEEP_ENV = ("PATH", "LANG", "TMPDIR", "NODE_EXTRA_CA_CERTS")
PROVIDER = "openai-compatible"
TOKEN_ENV = "UNDENIA_GATEWAY_TOKEN"  # the name of a variable, not a token


def letta() -> str | None:
    """The ``letta`` command, or None when it is not installed."""
    return os.environ.get("LETTA_BIN") or shutil.which("letta")


@dataclass
class Run:
    """One command."""

    code: int
    seconds: float
    output: str


class Letta:
    """A home directory with Letta Code connected to a gateway."""

    def __init__(self, work: Path, gateway: str, token: str) -> None:
        command = letta()
        if command is None:
            raise RuntimeError("letta not found (set LETTA_BIN)")
        self.command = command
        self.home, self.project = work / "home", work / "project"
        self.home.mkdir(parents=True)
        self.project.mkdir()
        self.gateway, self.token = gateway, token
        self.env = {k: v for k, v in os.environ.items() if k in KEEP_ENV}
        self.env |= {
            "HOME": str(self.home),
            # The agent runs "letta mcp call" from its shell.
            "PATH": f"{Path(command).parent}{os.pathsep}{os.environ['PATH']}",
            TOKEN_ENV: token,
            "NO_COLOR": "1",
            "LETTA_CODE_TELEM": "0",
            "DISABLE_AUTOUPDATER": "1",
        }

    def run(self, *args: str) -> Run:
        """``letta <args>``."""
        started = time.monotonic()
        out = subprocess.run(
            [self.command, *args],
            cwd=self.project,
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=100,
            check=False,
        )
        return Run(out.returncode, time.monotonic() - started, out.stdout + out.stderr)

    def connect(self) -> Run:
        """Keep agents here, and send model calls to the gateway."""
        self.run("backend", "local")
        url = f"{self.gateway}/openai/v1"
        return self.run("connect", PROVIDER, "--base-url", url, "--api-key", self.token)

    def connect_to(self, gateway: str) -> None:
        """Change the gateway's address where ``letta connect`` keeps it."""
        path = self.home / ".letta" / "lc-local-backend" / "providers" / "auth.json"
        stored = json.loads(path.read_text())
        stored["providers"][PROVIDER]["base_url"] = f"{gateway}/openai/v1"
        path.write_text(json.dumps(stored))

    @property
    def settings(self) -> Path:
        """Letta Code's settings, where ``/mcp add`` keeps the MCP servers."""
        return self.home / ".letta" / "settings.json"

    def add_mcp(self) -> str:
        """What ``/mcp add --transport http records <url> --auth-env ...`` writes.

        ``/mcp`` exists in the interactive interface only. Returns the agent.
        """
        settings = json.loads(self.settings.read_text())
        agent = settings["agents"][-1]
        headers = {"Authorization": f"Bearer ${{{TOKEN_ENV}}}"}
        url = f"{self.gateway}/mcp/records"
        server = {"name": "records", "transport": "http", "url": url, "headers": headers}
        agent["mcpServers"] = [server]
        self.settings.write_text(json.dumps(settings))
        return str(agent["agentId"])

    def ask(self, prompt: str, model: str, *args: str) -> Run:
        """One prompt, without a terminal."""
        return self.run("-p", prompt, "-m", f"{PROVIDER}/{model}", *args)


def start_mcp(port: int) -> subprocess.Popen[bytes]:
    """The fake MCP server in its own process, ready to answer."""
    proc = subprocess.Popen(
        [sys.executable, str(Path(fake_mcp.__file__)), str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
        except OSError:
            time.sleep(0.1)
        else:
            return proc
    proc.kill()
    raise RuntimeError("the fake MCP server did not start")
