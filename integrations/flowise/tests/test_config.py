# SPDX-License-Identifier: Apache-2.0
"""The shipped configurations hold no token and are the ones the guides show."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import flowise

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT.parents[1] / "docs" / "src" / "content" / "docs"


def test_mcp_node_reads_the_token_from_a_variable() -> None:
    server = json.loads((ROOT / "config" / "mcp.json").read_text())
    assert server["headers"] == {"Authorization": "Bearer {{$vars.UNDENIA_GATEWAY_TOKEN}}"}


def test_environment() -> None:
    env = flowise.environment("https://gateway.example.com", "")
    assert env == {
        "UNDENIA_GATEWAY_TOKEN": "",
        "OPENAI_BASE_URL": "https://gateway.example.com/openai/v1",
        "ANTHROPIC_BASE_URL": "https://gateway.example.com/anthropic",
    }


@pytest.mark.parametrize("lang", ["en", "fr", "es"])
def test_guides_show_the_shipped_files(lang: str) -> None:
    guide = (DOCS / lang / "guides" / "flowise.md").read_text()
    block = guide.split("```json\n", 1)[1].split("```", 1)[0]
    assert json.loads(block) == json.loads((ROOT / "config" / "mcp.json").read_text())
    shipped = (ROOT / "config" / "flowise.env").read_text().splitlines()
    for line in shipped:
        if "BASE_URL=" in line:
            assert line in guide
