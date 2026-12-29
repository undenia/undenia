# SPDX-License-Identifier: Apache-2.0
"""The shipped configuration, read as Continue reads it."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

import session

SECRET = "${{ secrets.UNDENIA_GATEWAY_TOKEN }}"


def test_everything_goes_through_the_gateway() -> None:
    config = yaml.safe_load(session.CONFIG.read_text())
    assert config["models"]
    for model in config["models"]:
        # Without apiBase, Continue calls the provider itself.
        assert model["apiBase"] == f"{session.EXAMPLE_GATEWAY}/openai/v1"
        assert model["apiKey"] == SECRET
    assert config["mcpServers"]
    for server in config["mcpServers"]:
        assert server["url"].startswith(f"{session.EXAMPLE_GATEWAY}/mcp/")
        assert server["requestOptions"]["headers"] == {"Authorization": f"Bearer {SECRET}"}


def test_the_configuration_of_a_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = yaml.safe_load(session.config("http://127.0.0.1:1", "other"))
    assert config["models"][0]["apiBase"] == "http://127.0.0.1:1/openai/v1"
    assert config["models"][0]["model"] == "other"
    assert config["mcpServers"][0]["url"] == "http://127.0.0.1:1/mcp/records"
    broken = tmp_path / "config.yaml"
    broken.write_text("name: x\n")
    monkeypatch.setattr(session, "CONFIG", broken)
    with pytest.raises(RuntimeError, match="two gateway addresses"):
        session.config("http://127.0.0.1:1")
