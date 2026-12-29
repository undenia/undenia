# SPDX-License-Identifier: Apache-2.0
"""Run the real Aider, headless, in a throw-away repository.

``AIDER`` is the path of the ``aider`` command (else the one on ``PATH``).
Aider is not in this project's lock file: it pins some hundred packages of its
own, and is installed apart, like users do (``uv tool install``).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import fake_provider

CONFIG = Path(__file__).resolve().parents[1] / "config" / "aider.conf.yml"


def aider() -> str | None:
    """The ``aider`` command, or None when it is not installed."""
    return os.environ.get("AIDER") or shutil.which("aider")


def config(gateway: str) -> str:
    """The shipped configuration, with this run's gateway."""
    key = "openai-api-base"
    text, n = re.subn(rf"(?m)^{key}: .*$", f"{key}: {gateway}/openai/v1", CONFIG.read_text())
    if n != 1:
        raise RuntimeError(f"{CONFIG}: {key} not found once")
    return text


@dataclass
class Run:
    """One run of Aider."""

    code: int
    seconds: float
    output: str
    source: str
    commits: list[str]
    files: str


def _git(repo: Path, *args: str) -> str:
    who = ["-c", "user.name=test", "-c", "user.email=test@example.com"]
    out = subprocess.run(["git", *who, *args], cwd=repo, check=True, capture_output=True, text=True)
    return out.stdout


def run(work: Path, gateway: str, token: str, message: str, *args: str) -> Run:
    """Ask Aider for one change, with the shipped configuration.

    ``work`` must not exist: it gets a home directory and a git repository
    holding ``invoice.py``.
    """
    command = aider()
    if command is None:
        raise RuntimeError("aider not found (set AIDER)")
    home, repo = work / "home", work / "repo"
    home.mkdir(parents=True)
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "invoice.py").write_text(fake_provider.SOURCE)
    (repo / ".aider.conf.yml").write_text(config(gateway))
    (repo / ".gitignore").write_text(".aider*\n")
    _git(repo, "add", "invoice.py", ".gitignore")
    _git(repo, "commit", "-qm", "start")
    skip = ("AIDER_", "OPENAI_", "ANTHROPIC_")
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(skip)},
        "HOME": str(home),
        "OPENAI_API_KEY": token,
        "NO_COLOR": "1",
        # litellm's price list, from its package rather than from GitHub.
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",
    }
    started = time.monotonic()
    out = subprocess.run(
        [command, "--yes-always", *args, "--message", message, "invoice.py"],
        cwd=repo,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    seconds = time.monotonic() - started
    kept = [p for p in work.rglob("*") if p.is_file() and ".git/" not in str(p)]
    return Run(
        code=out.returncode,
        seconds=seconds,
        output=out.stdout + out.stderr,
        source=(repo / "invoice.py").read_text(),
        commits=_git(repo, "log", "--format=%s").splitlines(),
        files="\n".join(p.read_text(errors="replace") for p in kept),
    )
