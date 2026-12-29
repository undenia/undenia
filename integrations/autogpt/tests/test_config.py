# SPDX-License-Identifier: Apache-2.0
"""The shipped configuration holds no token and is the one the guides show."""

from __future__ import annotations

from pathlib import Path

import pytest

import autogpt

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT.parents[1] / "docs" / "src" / "content" / "docs"


def shipped() -> list[str]:
    lines = (ROOT / "config" / "autogpt.env").read_text().splitlines()
    return [line for line in lines if line and not line.startswith("#")]


def test_everything_goes_to_the_gateway() -> None:
    env = autogpt.environment("https://gateway.test", "")
    addresses = {k: v for k, v in env.items() if k.endswith("_URL")}
    assert addresses == {
        "OPENAI_BASE_URL": "https://gateway.test/openai/v1",
        "ANTHROPIC_BASE_URL": "https://gateway.test/anthropic",
        "CHAT_BASE_URL": "https://gateway.test/openai/v1",
    }
    assert "CHAT_API_KEY=" in shipped()


@pytest.mark.parametrize("lang", ["en", "fr", "es"])
def test_guides_show_the_shipped_file(lang: str) -> None:
    guide = (DOCS / lang / "guides" / "autogpt.md").read_text().splitlines()
    for line in shipped():
        assert any(
            shown == line or (line.endswith("=") and shown.startswith(line)) for shown in guide
        ), line
