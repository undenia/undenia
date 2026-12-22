# SPDX-License-Identifier: Apache-2.0
"""The example files are what the setup writes, and pass its check."""

from __future__ import annotations

from typing import Any

import tomlkit

import setup_codex as sc
from tests.conftest import ROOT

GW = "http://127.0.0.1:8787"


def load(name: str) -> dict[str, Any]:
    doc: dict[str, Any] = tomlkit.parse((ROOT / "config" / name).read_text()).unwrap()
    return doc


def test_example_config_passes_check() -> None:
    doc = load("config.toml")
    assert sc.check_config(doc, GW, otel=True) == []
    assert sc.token_hidden(doc)
    assert doc["otel"]["metrics_exporter"] == "none"


def test_example_config_holds_no_token() -> None:
    text = (ROOT / "config" / "config.toml").read_text()
    assert "Bearer" not in text
    assert "UNDENIA_TOKEN" in text


def test_requirements_pin_the_gateway() -> None:
    req = load("requirements.toml")
    assert req["model_provider"] == "undenia"
    assert req["allowed_model_providers"] == ["undenia"]
    assert req["model_providers"]["undenia"]["base_url"] == f"{GW}/openai/v1"
    assert req["model_providers"]["undenia"]["env_key"] == "UNDENIA_TOKEN"
    assert req["mcp_servers"]["records"]["identity"] == {"command": "undenia-gateway"}
    assert req["mcp_servers"]["docs"]["identity"]["url"].startswith(f"{GW}/mcp/")
    assert req["otel"] == {"metrics_exporter": "none", "log_user_prompt": False}
