# SPDX-License-Identifier: Apache-2.0
"""The shipped recipe and example files."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

import setup_goose as sg

ROOT = Path(__file__).parent.parent
GW = "http://127.0.0.1:8787"


def render(text: str, params: dict[str, str]) -> str:
    """Goose renders the whole recipe as a template before parsing it."""
    return re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: params[m.group(1)], text)


def recipe(**params: str) -> dict[str, Any]:
    raw = (ROOT / "recipes" / "undenia-audited.yaml").read_text()
    defaults = {
        p["key"]: str(p.get("default", ""))
        for p in yaml.safe_load(re.sub(r"\{\{[^}]*\}\}", "x", raw))["parameters"]
    }
    data: dict[str, Any] = yaml.safe_load(render(raw, {**defaults, "task": "t", **params}))
    return data


def test_recipe_uses_the_undenia_provider() -> None:
    r = recipe(model="m1")
    assert r["settings"] == {"goose_provider": "undenia", "goose_model": "m1"}
    assert r["prompt"] == "t"
    assert {p["key"] for p in r["parameters"]} == {"task", "model", "gateway", "workdir"}
    task = next(p for p in r["parameters"] if p["key"] == "task")
    assert task["requirement"] == "required"


def test_recipe_extensions_all_go_through_the_gateway() -> None:
    r = recipe(gateway="https://gw.example.com", workdir="/srv/p")
    extensions = {e["name"]: e for e in r["extensions"]}
    cfg = {"GOOSE_PROVIDER": "undenia", "extensions": extensions}
    problems = sg.check_config(cfg, ROOT / "config", "https://gw.example.com")
    # Only the default in-process extensions are reported: a recipe replaces them.
    assert all("on by default" in p for p in problems), problems
    fs = extensions["filesystem"]
    assert sg.is_wrapped(fs)
    assert fs["args"][fs["args"].index("--gateway") + 1] == "https://gw.example.com"
    assert fs["args"][-1] == "/srv/p"
    assert fs["env_keys"] == ["UNDENIA_GATEWAY_TOKEN"]


def test_recipe_pins_the_mcp_server_it_downloads() -> None:
    fs = next(e for e in recipe()["extensions"] if e["name"] == "filesystem")
    package = next(a for a in fs["args"] if a.startswith("@modelcontextprotocol/"))
    assert re.fullmatch(r"@modelcontextprotocol/server-filesystem@\d+\.\d+\.\d+", package)


def test_example_config_holds_no_secret() -> None:
    for path in [ROOT / "config" / "config.yaml", ROOT / "recipes" / "undenia-audited.yaml"]:
        text = path.read_text()
        assert "ugw1." not in text
        for value in re.findall(r"Bearer\s+([^\s\"]+)", text):
            assert value == "${UNDENIA_TOKEN}", path
