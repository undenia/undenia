# SPDX-License-Identifier: Apache-2.0
"""Run Continue's real command line (``cn``), headless, with the shipped configuration.

``CONTINUE_BIN`` is the path of the ``cn`` command (else the one on ``PATH``);
``install_continue.sh`` installs one.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import fake_mcp

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "config.yaml"
EXAMPLE_GATEWAY = "https://gateway.example.com"
KEEP_ENV = ("PATH", "LANG", "TMPDIR", "NODE_EXTRA_CA_CERTS")


def cn() -> str | None:
    """The ``cn`` command, or None when it is not installed."""
    return os.environ.get("CONTINUE_BIN") or shutil.which("cn")


def config(gateway: str, model: str = "gpt-4.1") -> str:
    """The shipped configuration, with this run's gateway and model."""
    text = CONFIG.read_text()
    if text.count(f": {EXAMPLE_GATEWAY}/") != 2:
        raise RuntimeError(f"{CONFIG}: expected two gateway addresses")
    return text.replace(EXAMPLE_GATEWAY, gateway).replace("model: gpt-4.1\n", f"model: {model}\n")


@dataclass
class Run:
    """One run of ``cn``."""

    code: int
    seconds: float
    output: str
    files: str


def run(work: Path, gateway: str, token: str, prompt: str, model: str = "gpt-4.1") -> Run:
    """Give ``cn`` one prompt. ``work`` must not exist: it gets a home and a project."""
    command = cn()
    if command is None:
        raise RuntimeError("cn not found (set CONTINUE_BIN)")
    home, project = work / "home", work / "project"
    (home / ".continue").mkdir(parents=True)
    project.mkdir()
    (home / ".continue" / "config.yaml").write_text(config(gateway, model))
    env = {k: v for k, v in os.environ.items() if k in KEEP_ENV}
    env |= {"HOME": str(home), "UNDENIA_GATEWAY_TOKEN": token, "NO_COLOR": "1"}
    settings = home / ".continue" / "config.yaml"
    started = time.monotonic()
    out = subprocess.run(
        [command, "--config", str(settings), "-p", prompt],
        cwd=project,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    seconds = time.monotonic() - started
    kept = [p for p in work.rglob("*") if p.is_file()]
    return Run(
        code=out.returncode,
        seconds=seconds,
        output=out.stdout + out.stderr,
        files="\n".join(p.read_text(errors="replace") for p in kept),
    )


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
