# SPDX-License-Identifier: Apache-2.0
"""A real ContextForge gateway with the example configuration, in front of an MCP server."""

from __future__ import annotations

import json
import socket
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from .conftest import FakeSensor
from .gateway import USER, contextforge
from .mcp_server import RESULT_TEXT

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "plugins.yaml"
ARGUMENT = "ARG-MARK-7781"

pytestmark = pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Unix sockets only")


@pytest.fixture
def sensor() -> Iterator[FakeSensor]:
    # In /tmp: the path of a Unix socket is limited to about 100 bytes.
    path = Path(tempfile.mkdtemp(prefix="undenia-cf-")) / "sdk.sock"
    sensor = FakeSensor(path)
    yield sensor
    sensor.close()
    path.parent.rmdir()


def wait_events(sensor: FakeSensor, count: int) -> list[dict[str, Any]]:
    deadline = time.monotonic() + 10
    while len(sensor.lines) < count and time.monotonic() < deadline:
        time.sleep(0.05)
    return sensor.events


def test_calls_are_recorded(sensor: FakeSensor, tmp_path: Path) -> None:
    extra = {"UNDENIA_ENDPOINT": f"unix://{sensor.path}"}
    with contextforge(tmp_path / "cf", EXAMPLE, extra) as cf:
        ok = cf.call("payroll-payroll-lookup", {"query": ARGUMENT})
        assert ok["result"]["content"][0]["text"] == RESULT_TEXT
        assert cf.call("payroll-broken-tool", {"query": ARGUMENT})["result"]["isError"] is True
        events = wait_events(sensor, 4)
        assert cf.runs() == ["payroll_lookup", "broken_tool"]
    assert [e["kind"] for e in events] == ["mcp.call", "mcp.result"] * 2
    data = [e["data"] for e in events]
    assert [d["tool"] for d in data] == ["payroll_lookup"] * 2 + ["broken_tool"] * 2
    assert all(d["server"].startswith("mcp:localhost:") for d in data)
    assert [d["status"] for d in data if "status" in d] == ["ok", "error"]
    assert data[0]["call_id"] == data[1]["call_id"]
    raw = json.dumps(events)
    for secret in (ARGUMENT, RESULT_TEXT, "MARK", USER, "Bearer", "eyJ"):
        assert secret not in raw


def test_strict_mode_refuses_when_undenia_is_down(sensor: FakeSensor, tmp_path: Path) -> None:
    config = tmp_path / "plugins.yaml"
    text = EXAMPLE.read_text()
    config.write_text(text.replace("strict: false", "strict: true"))
    extra = {"UNDENIA_ENDPOINT": f"unix://{sensor.path}", "PLUGINS_FAIL_ON_PLUGIN_ERROR": "true"}
    with contextforge(tmp_path / "cf", config, extra) as cf:
        assert "result" in cf.call("payroll-payroll-lookup", {"query": ARGUMENT})
        events = wait_events(sensor, 2)
        assert events[0]["data"]["declared_before_call"] is True
        sensor.close()
        refused = cf.call("payroll-payroll-lookup", {"query": ARGUMENT})
        assert "UNDENIA_NOT_RECORDED" in json.dumps(refused)
        assert cf.runs() == ["payroll_lookup"]  # the second call never reached the server


def test_calls_go_through_when_undenia_is_down(tmp_path: Path) -> None:
    extra = {"UNDENIA_ENDPOINT": f"unix://{tmp_path / 'absent.sock'}"}
    with contextforge(tmp_path / "cf", EXAMPLE, extra) as cf:
        ok = cf.call("payroll-payroll-lookup", {"query": ARGUMENT})
        assert ok["result"]["content"][0]["text"] == RESULT_TEXT


def test_a_plugin_that_cannot_load_stops_contextforge(tmp_path: Path) -> None:
    """The documented settings of strict mode: a mistake never leaves calls unrecorded."""
    config = tmp_path / "plugins.yaml"
    config.write_text(EXAMPLE.read_text().replace("strict: false", "stric: true"))
    with (
        pytest.raises(RuntimeError, match="unknown Undenia plugin settings: stric"),
        contextforge(tmp_path / "cf", config, {"PLUGINS_FAIL_ON_PLUGIN_ERROR": "true"}),
    ):
        pass
