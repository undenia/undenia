# SPDX-License-Identifier: Apache-2.0
"""Reads a client configuration produced by ``undenia-gateway mcp-config`` the
way the client does, and returns how the client would start or reach the
server.

Each client has its own file format and its own variable syntax; this module
implements, per client, the part of the documented behaviour that the
snippets rely on (see design/0003-mcp-client-setups.md for the sources). The
end-to-end run then starts the stdio server or connects to the URL exactly as
described, so a snippet that a client would misread fails the run.
"""

from __future__ import annotations

import json
import re
import subprocess
import tomllib
from dataclasses import dataclass, field
from typing import Any

import yaml

PLACEHOLDER = "<gateway token>"
VSCODE_INPUT = "${input:undenia-gateway-token}"

# Variables a stdio server inherits from the client in any case.
BASE_ENV = ("PATH", "HOME", "LANG", "TMPDIR", "SYSTEMROOT", "NO_PROXY", "no_proxy")


@dataclass
class StdioLaunch:
    """A stdio server as the client starts it."""

    command: str
    args: list[str]
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class HttpTarget:
    """A Streamable HTTP server as the client reaches it."""

    url: str
    headers: dict[str, str] = field(default_factory=dict)


def _sub(pattern: str, value: str, env: dict[str, str]) -> str:
    return re.sub(pattern, lambda m: env.get(m.group(1), m.group(2) or ""), value)


def expand(client: str, value: str, env: dict[str, str], token: str) -> str:
    """Expands ``value`` with the client's own syntax."""
    if client in {"claude-code", "copilot"}:
        # ${VAR} and ${VAR:-default}
        return _sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}", value, env)
    if client in {"gemini", "goose"}:
        value = _sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)()\}", value, env)
        return _sub(r"\$([A-Za-z_][A-Za-z0-9_]*)()", value, env)
    if client in {"cursor", "windsurf"}:
        return _sub(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)()\}", value, env)
    if client == "opencode":
        return _sub(r"\{env:([A-Za-z_][A-Za-z0-9_]*)()\}", value, env)
    if client == "continue":
        # Local secrets come from ~/.continue/.env or the environment.
        return _sub(r"\$\{\{\s*secrets\.([A-Za-z_][A-Za-z0-9_]*)()\s*\}\}", value, env)
    if client == "vscode":
        # Prompted once (password input) and kept in VS Code's secret storage.
        return value.replace(VSCODE_INPUT, token)
    if client in {"claude-desktop", "cline", "zed"}:
        # No interpolation: the user replaces the placeholder.
        return value.replace(PLACEHOLDER, token)
    return value


def _run_helper(command: str, env: dict[str, str]) -> dict[str, str]:
    """Runs a headers helper (a shell command printing a JSON object)."""
    # Clients run the helper through a shell, so does this check.
    out = subprocess.run(  # noqa: S602
        command, shell=True, env=env, capture_output=True, text=True, timeout=10, check=True
    )
    headers = json.loads(out.stdout)
    assert isinstance(headers, dict)
    return {str(k): str(v) for k, v in headers.items()}


def _base(env: dict[str, str]) -> dict[str, str]:
    return {k: env[k] for k in BASE_ENV if k in env}


# Gemini CLI hides these variables from MCP servers and header expansion
# unless listed in security.environmentVariableRedaction.allowed
# (packages/core/src/services/environmentSanitization.ts).
GEMINI_HIDDEN = re.compile(
    r"TOKEN|SECRET|PASSWORD|PASSWD|KEY|AUTH|CREDENTIAL|CREDS|PRIVATE|CERT", re.IGNORECASE
)


def gemini_env(env: dict[str, str], allowed: list[str]) -> dict[str, str]:
    keep = {a.upper() for a in allowed}
    return {
        k: v
        for k, v in env.items()
        if k.startswith("GEMINI_CLI_") or k.upper() in keep or not GEMINI_HIDDEN.search(k)
    }


def parse(client: str, text: str) -> dict[str, Any]:
    if client == "codex":
        return tomllib.loads(text)
    if client in {"continue", "goose"}:
        loaded = yaml.safe_load(text)
        assert isinstance(loaded, dict)
        return loaded
    loaded = json.loads(text)
    assert isinstance(loaded, dict)
    return loaded


def resolve(
    client: str, text: str, name: str, env: dict[str, str], token: str
) -> StdioLaunch | HttpTarget:
    """How ``client`` starts or reaches server ``name`` from its configuration.

    ``env`` is the environment the client runs in; a stdio server receives
    only what the client passes on (its declared variables plus the basics),
    so that a snippet which does not deliver the token fails.
    """
    doc = parse(client, text)
    if client == "gemini":
        allowed = doc.get("security", {}).get("environmentVariableRedaction", {}).get("allowed", [])
        env = gemini_env(env, allowed)

    def x(v: str) -> str:
        return expand(client, v, env, token)

    def declared_env(e: dict[str, str] | None) -> dict[str, str]:
        return {**_base(env), **{k: x(v) for k, v in (e or {}).items()}}

    if client == "codex":
        e = doc["mcp_servers"][name]
        if "command" in e:
            launch_env = _base(env)
            for var in e.get("env_vars", []):
                if var in env:
                    launch_env[var] = env[var]
            launch_env.update(e.get("env", {}))
            return StdioLaunch(e["command"], list(e["args"]), launch_env)
        headers = dict(e.get("http_headers", {}))
        if "bearer_token_env_var" in e:
            headers["Authorization"] = f"Bearer {env[e['bearer_token_env_var']]}"
        if "http_headers_helper" in e:
            headers.update(_run_helper(e["http_headers_helper"], env))
        return HttpTarget(e["url"], headers)

    if client == "goose":
        e = doc["extensions"][name]
        assert e["enabled"] is True
        keys = {k: env[k] for k in e.get("env_keys", []) if k in env}
        envs = {**keys, **e.get("envs", {})}
        if e["type"] == "stdio":
            return StdioLaunch(e["cmd"], list(e["args"]), {**_base(env), **envs})
        assert e["type"] == "streamable_http"
        headers = {k: expand(client, v, envs, token) for k, v in e.get("headers", {}).items()}
        return HttpTarget(e["uri"], headers)

    if client == "continue":
        (e,) = [s for s in doc["mcpServers"] if s["name"] == name]
        if e.get("type", "stdio") == "stdio":
            return StdioLaunch(e["command"], list(e.get("args", [])), declared_env(e.get("env")))
        headers = e.get("requestOptions", {}).get("headers", {})
        return HttpTarget(e["url"], {k: x(v) for k, v in headers.items()})

    root = {"vscode": "servers", "opencode": "mcp", "zed": "context_servers"}.get(
        client, "mcpServers"
    )
    e = doc[root][name]
    if client == "opencode":
        assert e["enabled"] is True
        if e["type"] == "local":
            cmd = [x(c) for c in e["command"]]
            return StdioLaunch(cmd[0], cmd[1:], declared_env(e.get("environment")))
        assert e["type"] == "remote"
        return HttpTarget(e["url"], {k: x(v) for k, v in e.get("headers", {}).items()})

    url = e.get("url") or e.get("httpUrl") or e.get("serverUrl")
    if url is None:
        assert e.get("type", "stdio") == "stdio"
        launch_env = declared_env(e.get("env"))
        if client == "gemini":
            # Gemini passes its (sanitized) environment on, plus `env`.
            launch_env = {**env, **launch_env}
        return StdioLaunch(x(e["command"]), [x(a) for a in e.get("args", [])], launch_env)
    headers = {k: x(v) for k, v in e.get("headers", {}).items()}
    if "headersHelper" in e:
        headers.update(_run_helper(e["headersHelper"], env))
    return HttpTarget(x(url), headers)
