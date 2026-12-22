# SPDX-License-Identifier: Apache-2.0
"""The quickstart example runs as documented, against a fake provider and a fake local sensor."""

from __future__ import annotations

import importlib.util
import json
import socket
import threading
from pathlib import Path

import pytest

from .fake_openai import ANSWER_TEXT

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "quickstart.py"


class FakeSensor:
    """Accepts newline-delimited declared events on a Unix socket, like the sensor."""

    def __init__(self, path: Path) -> None:
        self.lines: list[bytes] = []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(path))
        self.sock.listen()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                data = b""
                while chunk := conn.recv(65536):
                    data += chunk
                self.lines += [line for line in data.split(b"\n") if line]


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Unix sockets only")
async def test_quickstart(
    fake_openai: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agents import tracing

    getter = getattr(tracing, "get_trace_processors", None)
    before = list(getter()) if getter else []
    sock = Path("/tmp") / f"undenia-test-{id(tmp_path)}.sock"  # short: AF_UNIX path limit
    sensor = FakeSensor(sock)
    monkeypatch.setenv("UNDENIA_ENDPOINT", f"unix://{sock}")
    monkeypatch.setenv("OPENAI_BASE_URL", fake_openai)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-secret")
    spec = importlib.util.spec_from_file_location("quickstart", EXAMPLE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        answer = await module.main("What is the weather in PARIS-MARK?")
    finally:
        tracing.set_trace_processors(before)
        sensor.sock.close()
        sock.unlink(missing_ok=True)
    assert answer == ANSWER_TEXT
    events = [json.loads(line) for line in sensor.lines]
    kinds = [e["kind"] for e in events]
    assert kinds.count("llm.request") == 3 and kinds.count("mcp.call") == 1
    assert {e["agent"]["id"] for e in events} == {"Triage", "Weather"}
    assert b"PARIS-MARK" not in b"".join(sensor.lines)
