# SPDX-License-Identifier: Apache-2.0
"""The hook process: events sent, and failures that never reach Goose."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from undenia.client import Client

from undenia_goose_hooks import HookConfig, run_hook
from undenia_goose_hooks import _hook as hook_module
from undenia_goose_hooks._hook import default_client

from .conftest import FAILING, Factory, MemoryTransport, make_factory, stdin

SHELL_OK: dict[str, Any] = {
    "event": "PostToolUse",
    "session_id": "20261222_1",
    "tool_call_id": "call_0",
    "tool_name": "shell",
    "tool_input": {"command": "echo hi"},
    "tool_output": {"content": [{"type": "text", "text": "hi"}], "isError": False},
    "working_dir": "/home/user/project",
}


def write_config(env: Mapping[str, str], **members: Any) -> Path:
    root = Path(env["PLUGIN_ROOT"])
    root.mkdir(parents=True, exist_ok=True)
    (root / "undenia.json").write_text(json.dumps({"v": 1, **members}))
    return root


def log_lines(env: Mapping[str, str]) -> list[dict[str, Any]]:
    path = Path(env["XDG_STATE_HOME"]) / "undenia" / "goose-hooks.log"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def dropped(env: Mapping[str, str]) -> int:
    path = Path(env["XDG_STATE_HOME"]) / "undenia" / "goose-hooks.dropped"
    text = path.read_text().strip() if path.exists() else ""
    return int(text) if text else 0


def test_declares_call_and_result(
    env: dict[str, str], transport: MemoryTransport, factory: Factory
) -> None:
    write_config(env, agent_id="goose-alice", goose_version="1.64.0")
    outcome = run_hook(stdin(SHELL_OK), env, client_factory=factory)
    assert (outcome.declared, outcome.sent, outcome.dropped, outcome.error) == (2, 2, 0, None)
    events = transport.events
    assert [e["kind"] for e in events] == ["mcp.call", "mcp.result"]
    assert all(e["agent"]["id"] == "goose-alice" for e in events)
    assert events[1]["data"]["via"] == {"name": "goose", "version": "1.64.0"}
    assert "hi" not in json.dumps(events)
    assert log_lines(env) == []


def test_skipped_and_ignored_events_send_nothing(
    env: dict[str, str], transport: MemoryTransport, factory: Factory
) -> None:
    write_config(env, skip_extensions=["records"])
    for payload in (
        {**SHELL_OK, "tool_name": "records__lookup"},
        {**SHELL_OK, "event": "PreToolUse"},
        {"event": "SessionStart", "session_id": "s"},
    ):
        outcome = run_hook(stdin(payload), env, client_factory=factory)
        assert outcome.declared == 0
    assert transport.events == []


@pytest.mark.parametrize(
    ("raw", "error"),
    [
        (b"{not json", "JSONDecodeError"),
        (b"[1, 2]", "TypeError"),
        (b"\xff\xfe", "JSONDecodeError"),
        (b"", "JSONDecodeError"),
    ],
)
def test_bad_payloads_are_logged(
    env: dict[str, str], transport: MemoryTransport, factory: Factory, raw: bytes, error: str
) -> None:
    outcome = run_hook(io.BytesIO(raw), env, client_factory=factory)
    assert outcome.error == error
    assert transport.events == []
    assert log_lines(env)[-1]["error"] == error


def test_oversized_payload(
    env: dict[str, str], factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hook_module, "MAX_PAYLOAD_BYTES", 10)
    outcome = run_hook(io.BytesIO(b"x" * (5 * 1024 * 1024)), env, client_factory=factory)
    assert outcome.error == "ValueError"


def test_invalid_configuration_is_logged(env: dict[str, str], factory: Factory) -> None:
    root = Path(env["PLUGIN_ROOT"])
    root.mkdir(parents=True)
    (root / "undenia.json").write_text("{")
    outcome = run_hook(stdin(SHELL_OK), env, client_factory=factory)
    assert outcome.error == "ConfigError"
    assert log_lines(env)[-1]["error"] == "ConfigError"


def test_failed_send_is_logged_counted_and_declared_later(env: dict[str, str]) -> None:
    write_config(env)
    down = MemoryTransport(fail=FAILING)
    outcome = run_hook(stdin(SHELL_OK), env, client_factory=make_factory(down))
    assert (outcome.declared, outcome.sent, outcome.dropped) == (2, 0, 2)
    assert dropped(env) == 2
    record = log_lines(env)[-1]
    assert record == {
        "time": record["time"],
        "event": "PostToolUse",
        "tool_name": "shell",
        "error": "https: ConnectionRefusedError",
        "dropped": 2,
    }
    # Still down: the earlier loss is kept, the new one added.
    run_hook(stdin(SHELL_OK), env, client_factory=make_factory(down))
    assert dropped(env) == 4
    # Back up: the count travels with the next events and is reset.
    up = MemoryTransport()
    run_hook(stdin(SHELL_OK), env, client_factory=make_factory(up))
    assert [e["data"]["connector_dropped"] for e in up.events] == [4, 4]
    assert dropped(env) == 0


def test_client_factory_error_keeps_the_count(env: dict[str, str]) -> None:
    write_config(env)

    def broken(config: HookConfig, env: Mapping[str, str]) -> Client:
        raise ValueError("endpoint must start with unix://, pipe:// or https://")

    outcome = run_hook(stdin(SHELL_OK), env, client_factory=broken)
    assert outcome.error == "ValueError"
    assert outcome.dropped == 2
    assert dropped(env) == 2


def test_log_file_rotation_and_custom_path(
    env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "custom" / "hook.log"
    write_config(env, log_file=str(log))
    monkeypatch.setattr(hook_module, "MAX_LOG_BYTES", 10)
    for _ in range(3):
        run_hook(io.BytesIO(b"{"), env, client_factory=make_factory(MemoryTransport()))
    assert log.exists() and log.with_name("hook.log.1").exists()
    assert len(log.read_text().splitlines()) == 1


def test_unwritable_state_never_raises(env: dict[str, str], tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("")
    env["XDG_STATE_HOME"] = str(blocker)  # a file: the state dir cannot be created
    write_config(env)
    outcome = run_hook(
        stdin(SHELL_OK), env, client_factory=make_factory(MemoryTransport(fail=FAILING))
    )
    assert outcome.dropped == 2


def test_default_client_reads_the_environment(env: dict[str, str], tmp_path: Path) -> None:
    config = HookConfig(endpoint="https://gw.example", agent_id="from-file")
    client = default_client(
        config,
        {
            "UNDENIA_ENDPOINT": "unix:///tmp/undenia-test.sock",
            "UNDENIA_GOOSE_AGENT_ID": "from-env",
        },
    )
    try:
        assert client.agent["id"] == "from-env"
    finally:
        client.close(timeout=0.1)
    client = default_client(config, {"UNDENIA_TOKEN": "tok"})
    try:
        assert client.agent["id"] == "from-file"
    finally:
        client.close(timeout=0.1)


def test_send_is_bounded_by_the_timeout(env: dict[str, str]) -> None:
    class Slow(MemoryTransport):
        def send(self, batch: list[bytes]) -> None:
            time.sleep(5)

    write_config(env, timeout=0.2)
    start = time.monotonic()
    outcome = run_hook(stdin(SHELL_OK), env, client_factory=make_factory(Slow()))
    assert time.monotonic() - start < 3
    assert outcome.sent == 0


def run_process(payload: bytes, env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-I", "-m", "undenia_goose_hooks", "hook"],
        input=payload,
        capture_output=True,
        env={**env, "PATH": os.environ.get("PATH", "")},
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    "payload",
    [
        json.dumps(SHELL_OK).encode(),
        json.dumps({**SHELL_OK, "event": "PreToolUse"}).encode(),
        b"garbage",
    ],
)
def test_process_always_exits_0_and_prints_nothing(env: dict[str, str], payload: bytes) -> None:
    # No sensor at this socket: the events are lost, Goose is not affected.
    write_config(env, endpoint="unix:///nonexistent/undenia.sock", mode="pre-and-post")
    proc = run_process(payload, env)
    assert proc.returncode == 0
    assert proc.stdout == b""  # stdout could carry a PreToolUse decision


def test_main_swallows_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> None:
        raise SystemExit(2)

    monkeypatch.setattr(hook_module, "run_hook", boom)
    assert hook_module.main([]) == 0
