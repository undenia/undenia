# SPDX-License-Identifier: Apache-2.0
"""examples/quickstart.py runs as documented, sending to a Unix socket like the local sensor."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

EXAMPLE = Path(__file__).parents[1] / "examples" / "quickstart.py"


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Unix sockets only")
def test_quickstart_sends_to_the_sensor_socket() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "sdk.sock")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(path)
        server.listen()
        lines: list[bytes] = []

        def serve() -> None:
            server.settimeout(60)
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                with conn:
                    data = b""
                    while chunk := conn.recv(65536):
                        data += chunk
                    lines.extend(line for line in data.split(b"\n") if line)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        env = {**os.environ, "UNDENIA_ENDPOINT": f"unix://{path}"}
        out = subprocess.run(  # noqa: S603 - our own example, with this interpreter
            [sys.executable, str(EXAMPLE)],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        server.close()
        assert out.returncode == 0, out.stderr
        assert "30 days notice" in out.stdout
        events = [json.loads(line) for line in lines]
        assert [e["kind"] for e in events] == [
            "llm.request",
            "llm.response",
            "mcp.call",
            "mcp.result",
            "llm.request",
            "llm.response",
        ]
        assert {e["agent"]["id"] for e in events} == {"contract_review"}
        wire = b"".join(lines)
        assert b"terminate" not in wire
        assert b"30 days" not in wire
