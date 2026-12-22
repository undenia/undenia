# SPDX-License-Identifier: Apache-2.0
"""The real OpenHands agent server, with ``--import-modules openhands_undenia.auto``.

Needs openhands-agent-server (installed in CI only); skipped without it.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("openhands.agent_server")

from .conftest import FakeProvider, tool_call


class SocketSink:
    """A stand-in for the local sensor: collects declared events on a Unix socket."""

    def __init__(self, path: Path) -> None:
        self.lines: list[bytes] = []
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(str(path))
        self.server.listen(8)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            data = b""
            while chunk := conn.recv(65536):
                data += chunk
            self.lines.extend(data.splitlines())
            conn.close()

    @property
    def events(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in list(self.lines)]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def short_tmp() -> Iterator[Path]:
    # Unix socket paths are limited to about 100 bytes: not under pytest's tmp_path.
    import shutil
    import tempfile

    path = Path(tempfile.mkdtemp(prefix="oh-as-"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


def test_agent_server_records_conversations(provider: FakeProvider, short_tmp: Path) -> None:
    sink = SocketSink(short_tmp / "sdk.sock")
    provider.script.extend(
        [
            {"tool_calls": [tool_call(f"c{i}", "finish", {"message": "AS-ANSWER-MARK"})]}
            for i in range(4)
        ]
    )
    port = free_port()
    env = {
        **os.environ,
        "UNDENIA_ENDPOINT": f"unix://{short_tmp / 'sdk.sock'}",
        "OPENHANDS_SUPPRESS_BANNER": "1",
    }
    log = (short_tmp / "server.log").open("wb")
    server = subprocess.Popen(  # noqa: S603 - fixed command line
        [
            sys.executable,
            "-m",
            "openhands.agent_server",
            "--import-modules",
            "openhands_undenia.auto",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        env=env,
        cwd=short_tmp,  # the server keeps its conversations under ./workspace
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.monotonic() + 120
        while True:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1).read()
                break
            except (OSError, urllib.error.URLError):
                assert time.monotonic() < deadline, (short_tmp / "server.log").read_text()[-3000:]
                time.sleep(0.5)
        body = {
            "agent_settings": {
                "llm": {
                    "usage_id": "agent",
                    "model": "openai/gpt-test",
                    "base_url": provider.url,
                    "api_key": "provider-key-TEST-0001",
                    "num_retries": 0,
                },
            },
            "workspace": {"working_dir": str(short_tmp / "ws")},
            "initial_message": {
                "role": "user",
                "content": [{"type": "text", "text": "AS-PROMPT-MARK"}],
                "run": True,
            },
        }
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/conversations",
            data=json.dumps(body).encode(),
            headers={"content-type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 - loopback
            conversation_id = json.loads(response.read())["id"]
        deadline = time.monotonic() + 60
        while True:
            kinds = [e["kind"] for e in sink.events]
            if "mcp.result" in kinds and "llm.response" in kinds:
                break
            assert time.monotonic() < deadline, (
                sink.events,
                (short_tmp / "server.log").read_text()[-3000:],
            )
            time.sleep(0.5)
    finally:
        server.terminate()
        server.wait(20)
        log.close()
    events = sink.events
    assert {e["agent"]["id"] for e in events} == {conversation_id}
    finish = [e for e in events if e["kind"] == "mcp.call"]
    assert finish and finish[0]["data"]["tool"] == "finish"
    assert finish[0]["data"]["server"] == "openhands:runtime"
    raw = b"\n".join(sink.lines)
    for secret in (b"AS-PROMPT-MARK", b"AS-ANSWER-MARK", b"provider-key-TEST-0001"):
        assert secret not in raw
