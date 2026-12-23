# SPDX-License-Identifier: Apache-2.0
"""The quickstart example runs as documented, against a fake provider and a fake local sensor."""

from __future__ import annotations

import importlib.util
import json
import socket
import threading
from pathlib import Path

import pytest

from openai_agents_undenia import UndeniaTracingProcessor

from .conftest import trace_processors
from .fake_openai import ANSWER_TEXT

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "quickstart.py"
_STOP = b"fake-sensor-stop\n"


class FakeSensor:
    """Accepts newline-delimited declared events on a Unix socket, like the sensor.

    The SDK's Unix transport opens one connection per batch, writes it and
    closes it: a batch counts as sent once it is in the socket, which can be
    before this server has read it. :meth:`stop` therefore makes a last
    connection and waits until the server reaches it: the listening socket
    accepts connections in order, so every batch written before has then been
    read in full.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lines: list[bytes] = []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(path))
        self.sock.listen(128)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while True:
            conn, _ = self.sock.accept()
            with conn:
                data = b""
                while chunk := conn.recv(65536):
                    data += chunk
            if data == _STOP:
                return
            self.lines += [line for line in data.split(b"\n") if line]

    def stop(self) -> None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as last:
            last.connect(str(self.path))
            last.sendall(_STOP)
        self._thread.join(timeout=10)
        assert not self._thread.is_alive(), "the fake sensor did not stop"
        self.sock.close()
        self.path.unlink(missing_ok=True)


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Unix sockets only")
async def test_quickstart(
    fake_openai: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agents import tracing

    before = trace_processors()
    sock = Path("/tmp") / f"undenia-test-{id(tmp_path)}.sock"  # short: AF_UNIX path limit
    sock.unlink(missing_ok=True)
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
        [processor] = trace_processors()  # installed with exclusive=True
        assert isinstance(processor, UndeniaTracingProcessor)
        # main() force-flushed: every event is written to the socket.
        assert processor.close()
        stats = processor.stats
    finally:
        tracing.set_trace_processors(before)
        sensor.stop()
    assert answer == ANSWER_TEXT
    assert stats.errors == 0 and stats.dropped_after_retries == 0
    assert stats.sent == stats.queued == len(sensor.lines)
    events = [json.loads(line) for line in sensor.lines]
    kinds = [e["kind"] for e in events]
    assert kinds.count("llm.request") == 3 and kinds.count("mcp.call") == 1
    assert {e["agent"]["id"] for e in events} == {"Triage", "Weather"}
    assert b"PARIS-MARK" not in b"".join(sensor.lines)
