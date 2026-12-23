# SPDX-License-Identifier: Apache-2.0
"""The example files are what the setup writes, and pass its check."""

from __future__ import annotations

import json
from typing import Any

import setup_gemini as sg
from tests.conftest import ROOT

GW = "http://127.0.0.1:8787"


def load(name: str) -> dict[str, Any]:
    doc: dict[str, Any] = json.loads((ROOT / "config" / name).read_text())
    return doc


def test_example_settings_pass_check() -> None:
    doc = load("settings.json")
    assert sg.check_settings(doc, GW, otel=True) == []
    assert doc["security"]["environmentVariableRedaction"]["enabled"] is True
    assert doc["privacy"]["usageStatisticsEnabled"] is False


def test_example_settings_hold_no_token() -> None:
    for name in ("settings.json", "system-settings.json"):
        text = (ROOT / "config" / name).read_text()
        assert "Bearer $UNDENIA_GATEWAY_TOKEN" in text or "Bearer ${" in text
        for line in text.splitlines():
            if "Bearer" in line:
                assert "Bearer $" in line


def test_system_settings_pin_the_gateway() -> None:
    system = load("system-settings.json")
    assert system["security"]["auth"] == {
        "selectedType": "gemini-api-key",
        "enforcedType": "gemini-api-key",
    }
    assert set(system["mcp"]["allowed"]) == set(system["mcpServers"])
    assert sg.is_wrapped(system["mcpServers"]["records"])
    assert sg.is_proxied(system["mcpServers"]["docs"], GW)
    assert sg.check_settings(system, GW, otel=True) == []
    # Merged over any user settings, the system file wins.
    user = {
        "security": {"auth": {"selectedType": "oauth-personal"}},
        "mcpServers": {"records": {"command": "npx"}, "bare": {"command": "npx"}},
        "telemetry": {"enabled": True, "logPrompts": True},
    }
    assert sg.check_settings(sg.merge_settings(user, system), GW, otel=True) == []
