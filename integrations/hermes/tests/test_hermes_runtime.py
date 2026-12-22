# SPDX-License-Identifier: Apache-2.0
"""Integration: a real Hermes Agent, headless, with the fake provider (no network, no key).

Up to 0.19, Hermes loads the plugin through its ``hermes_agent.plugins`` entry
point, as a user who ran ``pip install hermes-undenia`` and enabled ``undenia``
gets it. Hermes 1.x runs sessions in a background gateway, in an environment its
package manager builds, so the tests install the checkout as a directory plugin
there. Events go to a Unix socket that stands in for the sensor.

A Hermes 1.x gateway keeps the environment it started with and serves every
profile of a home, so each configuration below gets its own home. Skipped when
no ``hermes`` command is installed (``$HERMES_BIN`` overrides the one next to the
Python interpreter).
"""

from __future__ import annotations

import importlib.metadata
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from .conftest import SocketSink
from .fake_provider import ANSWER, WRITTEN, serve
from .hermes_runner import HermesHome, hermes_executable

pytestmark = [
    pytest.mark.hermes,
    pytest.mark.skipif(hermes_executable() is None, reason="Hermes Agent is not installed"),
]

PROMPT_MARK = "PROMPT-MARK-5150"
FILE_CONTENT = "FILE-CONTENT-MARK-2207 payroll of alice"
PROVIDER_KEY = "provider-credential-MARK-9931"


def _hermes_major() -> int:
    try:
        return int(importlib.metadata.version("hermes-agent").split(".")[0])
    except (importlib.metadata.PackageNotFoundError, ValueError):
        return 1


@dataclass
class Setup:
    """One Hermes home with fixed ``UNDENIA_*`` settings."""

    user_home: Path
    base_url: str
    env: dict[str, str]
    sink: SocketSink | None
    homes: list[HermesHome] = field(default_factory=list)

    def home(self, profile: str | None = None) -> HermesHome:
        root = self.user_home / ".hermes"
        if profile:
            root = root / "profiles" / profile
        h = HermesHome(root, base_url=self.base_url, api_key=PROVIDER_KEY)
        self.homes.append(h)
        return h

    def chat(self, prompt: str, profile: str | None = None) -> tuple[int, str]:
        done = self.home(profile).chat(prompt, env={"HOME": str(self.user_home), **self.env})
        return done.returncode, done.stdout + done.stderr

    def events(self, count: int, timeout: float = 30.0) -> list[dict[str, Any]]:
        assert self.sink is not None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and len(self.sink.events) < count:
            time.sleep(0.2)
        time.sleep(0.3)  # a straggler would show up here
        return self.sink.events

    def close(self) -> None:
        for h in self.homes[:1]:
            h.stop({"HOME": str(self.user_home)})
        if self.sink is not None:
            self.sink.close()


@pytest.fixture(scope="module")
def provider() -> Iterator[Any]:
    server = serve()
    yield server
    server.shutdown()


@pytest.fixture(scope="module")
def setup(
    tmp_path_factory: pytest.TempPathFactory, provider: Any
) -> Iterator[Callable[..., Setup]]:
    made: list[Setup] = []

    def make(*, sink: bool, **env: str) -> Setup:
        user_home = tmp_path_factory.mktemp("user")
        s = SocketSink() if sink else None
        environ = dict(env)
        environ["UNDENIA_ENDPOINT"] = s.endpoint if s else f"unix://{user_home}/nobody.sock"
        result = Setup(user_home, f"http://127.0.0.1:{provider.server_port}/v1", environ, s)
        if _hermes_major() >= 1:
            result.home().install_source_plugin()
        made.append(result)
        return result

    yield make
    for s in made:
        s.close()


@pytest.fixture(scope="module")
def recording(setup: Callable[..., Setup]) -> Setup:
    return setup(sink=True)


def test_tool_turn_is_declared(recording: Setup, tmp_path: Path) -> None:
    secret_file = tmp_path / "notes.txt"
    secret_file.write_text(FILE_CONTENT, encoding="utf-8")
    code, out = recording.chat(f"{PROMPT_MARK} please [tool] {secret_file}", profile="coder")
    assert code == 0, out
    assert ANSWER in out
    events = recording.events(6)
    kinds = [e["kind"] for e in events]
    assert kinds == [
        "llm.request",
        "llm.response",
        "mcp.call",
        "mcp.result",
        "llm.request",
        "llm.response",
    ], kinds
    assert all(e["type"] == "declared" for e in events)
    assert {e["agent"]["id"] for e in events} == {"coder"}
    call, result = events[2]["data"], events[3]["data"]
    assert (call["server"], call["tool"], call["toolset"]) == ("hermes:local", "read_file", "file")
    assert call["call_id"] == result["call_id"]
    assert result["status"] == "ok"
    llm = [e["data"] for e in events if e["kind"].startswith("llm.")]
    assert all(d["provider"] == "custom" and d["model"] == "fake-model" for d in llm)
    assert all(d["via"]["name"] == "hermes-agent" and d["via"].get("version") for d in llm)
    assert llm[1]["tokens_in"] == 11 and llm[1]["tokens_out"] == 7
    assert recording.sink is not None
    raw = recording.sink.raw
    secrets = (
        PROMPT_MARK,
        FILE_CONTENT,
        "payroll",
        "alice",
        ANSWER,
        PROVIDER_KEY,
        str(secret_file),
    )
    for secret in secrets:
        assert secret.encode() not in raw, secret


def test_failed_model_call_is_declared(recording: Setup) -> None:
    assert recording.sink is not None
    before = len(recording.sink.events)
    recording.chat("please [fail] now")
    events = recording.events(before + 2)[before:]
    assert [e["kind"] for e in events][:2] == ["llm.request", "llm.response"]
    failure = events[1]["data"]
    assert failure["error_code"] == "400"
    assert failure["error"] == "BadRequestError"
    assert events[0]["agent"]["id"] == "hermes"  # the default profile
    assert b"fake provider refused" not in recording.sink.raw


def test_undenia_down_does_not_break_hermes(setup: Callable[..., Setup], tmp_path: Path) -> None:
    target = tmp_path / "written.txt"
    code, out = setup(sink=False).chat(f"please [write] {target}")
    assert code == 0, out
    assert ANSWER in out
    assert target.read_text(encoding="utf-8") == WRITTEN


def test_strict_mode_blocks_tools_when_undenia_is_down(
    setup: Callable[..., Setup], tmp_path: Path
) -> None:
    target = tmp_path / "must-not-exist.txt"
    strict = setup(sink=False, UNDENIA_HERMES_STRICT="true", UNDENIA_HERMES_STRICT_TIMEOUT="1")
    code, out = strict.chat(f"please [write] {target}")
    assert code == 0, out
    assert not target.exists()


def test_strict_mode_lets_recorded_tools_run(setup: Callable[..., Setup], tmp_path: Path) -> None:
    target = tmp_path / "written.txt"
    strict = setup(sink=True, UNDENIA_HERMES_STRICT="true")
    code, out = strict.chat(f"please [write] {target}")
    assert code == 0, out
    assert target.read_text(encoding="utf-8") == WRITTEN
    calls = [e["data"] for e in strict.events(6) if e["kind"] == "mcp.call"]
    assert len(calls) == 1 and calls[0]["declared_before_call"] is True
    assert calls[0]["tool"] == "write_file"
