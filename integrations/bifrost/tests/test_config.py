# SPDX-License-Identifier: Apache-2.0
"""The shipped configuration: one plugin block, no secret, TLS checked."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BLOCK = json.loads((ROOT / "config" / "otel-plugin.json").read_text())
EXAMPLE = json.loads((ROOT / "examples" / "config.json").read_text())


def test_the_example_uses_the_documented_block() -> None:
    assert EXAMPLE["plugins"] == [BLOCK]


def test_guides_show_the_documented_block() -> None:
    docs = ROOT.parents[1] / "docs" / "src" / "content" / "docs"
    for lang in ("en", "fr", "es"):
        guide = (docs / lang / "guides" / "bifrost.md").read_text()
        shown = guide.split("```json\n")[1].split("```")[0]
        assert json.loads(shown) == {"plugins": [BLOCK]}, lang


def test_secrets_come_from_the_environment() -> None:
    assert BLOCK["config"]["headers"] == {"Authorization": "env.UNDENIA_AUTHORIZATION"}
    assert EXAMPLE["providers"]["openai"]["keys"][0]["value"].startswith("env.")
    assert EXAMPLE["governance"]["virtual_keys"][0]["value"].startswith("env.")


def test_the_certificate_of_the_gateway_is_checked() -> None:
    # Bifrost skips the check when `insecure` is left out.
    assert BLOCK["config"]["insecure"] is False


def test_bifrost_keeps_no_content_of_its_own() -> None:
    # Its log plugin must run, else streamed answers are missing from the spans.
    assert EXAMPLE["client"]["enable_logging"] is True
    assert EXAMPLE["client"]["disable_content_logging"] is True
