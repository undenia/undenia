# SPDX-License-Identifier: Apache-2.0
"""The shipped configurations are valid and are the ones the guides show."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"
DOCS = ROOT.parents[1] / "docs" / "src" / "content" / "docs"


def test_gateway_block() -> None:
    mcp = yaml.safe_load((CONFIG / "gateway.yaml").read_text())["mcp"]
    server = mcp["servers"][0]
    assert server["name"] == "docker"
    assert server["url"].endswith(":8811/mcp")
    assert server["bearer"] == {"env": "DOCKER_MCP_TOKEN"}


def test_stdio_client_holds_no_token() -> None:
    server = json.loads((CONFIG / "mcp.json").read_text())["mcpServers"]["docker"]
    assert server["env"] == {"UNDENIA_GATEWAY_TOKEN": "${UNDENIA_GATEWAY_TOKEN}"}


@pytest.mark.parametrize("lang", ["en", "fr", "es"])
def test_guides_show_the_shipped_files(lang: str) -> None:
    guide = (DOCS / lang / "guides" / "docker-mcp-gateway.md").read_text()
    block = guide.split("```yaml\n", 1)[1].split("```", 1)[0]
    assert yaml.safe_load(block) == yaml.safe_load((CONFIG / "gateway.yaml").read_text())
    block = guide.split("```json\n", 1)[1].split("```", 1)[0]
    assert json.loads(block) == json.loads((CONFIG / "mcp.json").read_text())
