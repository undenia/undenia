# SPDX-License-Identifier: Apache-2.0
"""Point a running Langflow at undenia-gateway, through Langflow's own API.

What it does, for the Langflow user that owns the API key:

* registers each MCP server named with ``--mcp`` as
  ``<gateway>/mcp/<name>`` with an ``Authorization: Bearer <token>`` header
  (Settings → MCP Servers), so every MCP tool call of every flow goes through
  the gateway's MCP proxy;
* with ``--openai``, stores the gateway as the OpenAI provider (Settings →
  Model Providers): ``OPENAI_BASE_URL`` = ``<gateway>/openai/v1`` and
  ``OPENAI_API_KEY`` = the gateway token, as encrypted global variables. The
  base URL is stored first: Langflow checks a new key with one model call to
  the provider's base URL (that call goes through the gateway too).

The gateway token is read from ``UNDENIA_TOKEN`` or ``--token-file``, never
from the command line. Standard library only; run it with any Python 3.11+.

Usage::

    export LANGFLOW_API_KEY=...        # Settings → Langflow API Keys
    export UNDENIA_TOKEN=$(undenia-gateway token --agent langflow-prod --ttl 86400 ...)
    python configure.py --langflow http://127.0.0.1:7860 \\
        --gateway https://gateway.example.com --openai --mcp github --mcp records
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


class Langflow:
    """The few Langflow API calls the setup needs, authenticated with an API key."""

    def __init__(self, url: str, api_key: str, timeout: float = 120) -> None:
        self.url = url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def call(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            self.url + path,
            data=data,
            method=method,
            headers={
                "x-api-key": self.api_key,
                "content-type": "application/json",
                "accept": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            raw = resp.read()
        return json.loads(raw) if raw else None

    def set_variable(self, name: str, value: str, kind: str) -> None:
        """Create or update a global variable (``Credential`` values are encrypted)."""
        existing = [v for v in self.call("GET", "/api/v1/variables/") or [] if v["name"] == name]
        if existing:
            self.call(
                "PATCH",
                f"/api/v1/variables/{existing[0]['id']}",
                {"id": existing[0]["id"], "value": value},
            )
        else:
            body = {"name": name, "value": value, "type": kind, "default_fields": []}
            self.call("POST", "/api/v1/variables/", body)

    def set_mcp_server(self, name: str, url: str, token: str) -> None:
        """Create or replace an MCP server reached over Streamable HTTP."""
        config = {"url": url, "headers": {"Authorization": f"Bearer {token}"}}
        try:
            self.call("POST", f"/api/v2/mcp/servers/{name}", config)
        except urllib.error.HTTPError as err:
            if err.code not in (400, 409):
                raise
            self.call("PATCH", f"/api/v2/mcp/servers/{name}", config)


def configure(
    langflow: Langflow, gateway: str, token: str, mcp: list[str], openai: bool
) -> list[str]:
    """Apply the setup; returns what was done, one line per change."""
    gateway = gateway.rstrip("/")
    done = []
    if openai:
        langflow.set_variable("OPENAI_BASE_URL", f"{gateway}/openai/v1", "Generic")
        langflow.set_variable("OPENAI_API_KEY", token, "Credential")
        done.append(f"OpenAI provider -> {gateway}/openai/v1")
    for name in mcp:
        langflow.set_mcp_server(name, f"{gateway}/mcp/{name}", token)
        done.append(f"MCP server {name} -> {gateway}/mcp/{name}")
    return done


def read_token(token_file: str | None) -> str:
    if token_file:
        return Path(token_file).read_text().strip()
    return os.environ.get("UNDENIA_TOKEN", "").strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument(
        "--langflow", default=os.environ.get("LANGFLOW_URL", "http://127.0.0.1:7860")
    )
    parser.add_argument("--gateway", required=True, help="the gateway's agent listener URL")
    parser.add_argument("--token-file", help="file holding the gateway token (else UNDENIA_TOKEN)")
    parser.add_argument("--mcp", action="append", default=[], help="MCP server name (repeat)")
    parser.add_argument(
        "--openai", action="store_true", help="store the gateway as the OpenAI provider"
    )
    args = parser.parse_args(argv)
    api_key = os.environ.get("LANGFLOW_API_KEY", "")
    token = read_token(args.token_file)
    if not api_key or not token:
        parser.error("set LANGFLOW_API_KEY and UNDENIA_TOKEN (or --token-file)")
    if not args.mcp and not args.openai:
        parser.error("nothing to do: give --openai and/or --mcp <name>")
    try:
        for line in configure(
            Langflow(args.langflow, api_key), args.gateway, token, args.mcp, args.openai
        ):
            print(line)
    except urllib.error.HTTPError as err:
        detail = err.read().decode(errors="replace")[:300]
        print(f"Langflow answered {err.code}: {detail}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
