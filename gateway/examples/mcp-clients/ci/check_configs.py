# SPDX-License-Identifier: Apache-2.0
"""Checks the MCP client snippets against the JSON schemas the clients publish.

Every example in ``gateway/examples/mcp-clients/`` and every snapshot in
``gateway/tests/snapshots/mcp-config/`` (the output of ``undenia-gateway
mcp-config``) is parsed in its format (JSON, TOML, YAML), and, for the
clients that publish a JSON schema of their configuration, validated against
the schema downloaded from its official location at run time. A client that
changes its format without keeping the old one fails this check: the weekly
CI run then opens an issue. The MCP registry entry (``server.json``) is
checked against the registry's schema as well.

    uv run --no-sync python check_configs.py            # downloads the schemas
    uv run --no-sync python check_configs.py --offline  # parse checks only
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
import urllib.request
from pathlib import Path
from typing import Any

import jsonschema
import yaml

HERE = Path(__file__).resolve().parent
EXAMPLES = HERE.parent
SNAPSHOTS = HERE.parents[2] / "tests" / "snapshots" / "mcp-config"
REGISTRY_ENTRY = HERE.parents[2] / "server.json"

# Schemas published by the clients (official locations).
SCHEMAS = {
    # https://developers.openai.com/codex/config-reference (also on SchemaStore)
    "codex": "https://developers.openai.com/codex/config-schema.json",
    # Referenced by SchemaStore for **/.gemini/settings.json
    "gemini": "https://raw.githubusercontent.com/google-gemini/gemini-cli/refs/heads/main/schemas/settings.schema.json",
    # "$schema" of opencode.json
    "opencode": "https://opencode.ai/config.json",
    # MCP registry server.json
    "registry": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
}


def client_of(path: Path) -> str:
    name = path.name.split(".")[0]
    return {"claude-desktop-connector": "claude-desktop"}.get(name, name)


def load(path: Path) -> Any:
    text = path.read_text()
    if path.suffix == ".toml":
        return tomllib.loads(text)
    if path.suffix == ".yaml":
        return yaml.safe_load(text)
    if path.suffix == ".json":
        return json.loads(text)
    return text


def fetch(url: str) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "undenia-ci"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read())
    assert isinstance(data, dict)
    return data


def validator(schema: dict[str, Any]) -> jsonschema.protocols.Validator:
    cls = jsonschema.validators.validator_for(schema)
    cls.check_schema(schema)
    return cls(schema)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true", help="skip the schema downloads")
    args = parser.parse_args()
    files = sorted(
        p
        for p in [*EXAMPLES.iterdir(), *SNAPSHOTS.iterdir(), REGISTRY_ENTRY]
        if p.is_file() and p.suffix in {".json", ".toml", ".yaml", ".txt"}
    )
    validators: dict[str, jsonschema.protocols.Validator] = {}
    if not args.offline:
        for client, url in SCHEMAS.items():
            validators[client] = validator(fetch(url))
            print(f"schema {client}: {url}")
    failures = 0
    checked: dict[str, int] = {}
    for path in files:
        doc = load(path)
        client = "registry" if path.name == "server.json" else client_of(path)
        if path.suffix != ".txt" and not isinstance(doc, dict):
            print(f"FAIL {path}: not a mapping")
            failures += 1
            continue
        v = validators.get(client)
        if v is None:
            continue
        errors = sorted(v.iter_errors(doc), key=lambda e: list(e.path))
        for e in errors:
            print(f"FAIL {path.relative_to(HERE.parents[2])}: {list(e.path)}: {e.message}")
        failures += bool(errors)
        checked[client] = checked.get(client, 0) + 1
    print(f"parsed {len(files)} files; validated against published schemas: {checked}")
    if not args.offline and set(checked) != set(SCHEMAS):
        print(f"FAIL expected files for every schema, got {sorted(checked)}")
        failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
