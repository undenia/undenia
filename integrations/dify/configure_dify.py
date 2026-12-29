#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Point a Dify workspace at undenia-gateway, through Dify's console API (#72).

Does what you would otherwise click in Dify's console:

``model``
    installs the OpenAI-API-compatible model provider plugin (from the Dify
    Marketplace, if missing) and adds a model whose API base URL is the
    gateway's OpenAI route and whose API key is the gateway token;
``mcp``
    adds (or updates) an MCP server whose URL is the gateway's MCP proxy
    ``/mcp/<name>``, with the gateway token as ``Authorization`` header;
``trace``
    turns on Dify's OpenTelemetry trace provider (Dify 1.20 or newer) for one
    app, exporting to the gateway's OTLP receiver ``/v1/otlp/traces``;
``check``
    lists what still bypasses the gateway (exit status 1 if anything does);
``setup``
    creates the first administrator of a new Dify installation (automation).

Running ``model``, ``mcp`` or ``trace`` again updates what it wrote instead of
adding a second entry: that is how the gateway token is rotated.

The gateway URL is the one Dify's containers use (``http://undenia-gateway:8787``
with ``docker-compose.undenia.yaml``). The gateway token comes from
``UNDENIA_TOKEN``; the Dify administrator's email and password from
``DIFY_EMAIL`` and ``DIFY_PASSWORD`` (or ``--email``). Neither the token nor the
password is ever printed, logged or passed on a command line.

Standard library only; Python 3.11 or newer.
"""

from __future__ import annotations

import argparse
import base64
import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

PLUGIN_ID = "langgenius/openai_api_compatible"
PROVIDER = f"{PLUGIN_ID}/openai_api_compatible"
# Tested in CI (examples/compose/ci/dify-versions.txt); another version can be
# given with --plugin. The identifier pins the package by its checksum.
DEFAULT_PLUGIN = (
    "langgenius/openai_api_compatible:0.0.93"
    "@d192ebfd01fb3217100e55a1e8a55273fed3039522004ca3a2e4d2b4874959a4"
)
CREDENTIAL_NAME = "undenia-gateway"
TRACE_PROVIDER = "otel"
USER_AGENT = "undenia-dify-setup/0.1"


class DifyError(Exception):
    """A console API call failed. The message never holds a secret."""

    def __init__(self, message: str, status: int = 0, code: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass
class Secrets:
    """Values that must never appear in an output or an error message."""

    values: set[str] = field(default_factory=set)

    def add(self, *values: str | None) -> None:
        for value in values:
            if value:
                self.values.add(value)
                self.values.add(base64.b64encode(value.encode()).decode())

    def redact(self, text: str) -> str:
        for value in sorted(self.values, key=len, reverse=True):
            text = text.replace(value, "***")
        return text


class Console:
    """A logged-in session on Dify's console API (``/console/api``).

    Dify 1.10 and newer keep the session in cookies and require the
    ``X-CSRF-Token`` header (the value of the ``csrf_token`` cookie) on
    changes; the password is sent Base64-encoded since 1.12 (plain before).
    """

    def __init__(self, base_url: str, secrets: Secrets, timeout: float = 60.0) -> None:
        self.base = base_url.rstrip("/")
        self.secrets = secrets
        self.timeout = timeout
        self.jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def _csrf(self) -> str | None:
        for cookie in self.jar:
            if cookie.name in {"csrf_token", "__Host-csrf_token"}:
                return cookie.value
        return None

    def request(self, method: str, path: str, body: object = None) -> Any:
        url = f"{self.base}/console/api{path}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("content-type", "application/json")
        req.add_header("user-agent", USER_AGENT)
        csrf = self._csrf()
        if csrf:
            req.add_header("X-CSRF-Token", csrf)
        try:
            with self._opener.open(req, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            raw = error.read()
            raise self._error(method, path, error.code, raw) from None
        except (urllib.error.URLError, OSError) as error:
            reason = getattr(error, "reason", error)
            raise DifyError(self.secrets.redact(f"{method} {path}: {reason}")) from None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return None

    def _error(self, method: str, path: str, status: int, raw: bytes) -> DifyError:
        code, message = "", ""
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            code = str(payload.get("code") or "")
            message = str(payload.get("message") or payload.get("error") or "")
        text = f"{method} {path}: HTTP {status}"
        if code:
            text += f" {code}"
        if message:
            text += f": {message[:300]}"
        return DifyError(self.secrets.redact(text), status, code)

    def setup(self, email: str, name: str, password: str) -> bool:
        """Create the first administrator; False if Dify is already set up."""
        state = self.request("GET", "/setup") or {}
        if state.get("step") == "finished":
            return False
        self.request("POST", "/setup", {"email": email, "name": name, "password": password})
        return True

    def login(self, email: str, password: str) -> None:
        encoded = base64.b64encode(password.encode()).decode()
        body = {"email": email, "remember_me": True}
        try:
            self.request("POST", "/login", {**body, "password": encoded})
        except DifyError as error:
            if error.status not in {400, 401}:
                raise
            # Dify 1.10 and 1.11 read the password in clear.
            self.request("POST", "/login", {**body, "password": password})
        if self._csrf() is None:
            raise DifyError("login: Dify set no session cookie (is this Dify 1.10 or newer?)")


# --- model provider ----------------------------------------------------------


def installed_plugins(console: Console) -> dict[str, str]:
    """Plugin id -> installed version."""
    found: dict[str, str] = {}
    page = 1
    while True:
        data = console.request("GET", f"/workspaces/current/plugin/list?page={page}&page_size=100")
        plugins = (data or {}).get("plugins") or []
        for plugin in plugins:
            found[str(plugin.get("plugin_id"))] = str(plugin.get("version") or "")
        if len(plugins) < 100:
            return found
        page += 1


def ensure_plugin(
    console: Console,
    identifier: str,
    timeout: float = 600.0,
    poll: float = 3.0,
    out: Callable[[str], None] = print,
) -> None:
    """Install the OpenAI-API-compatible plugin from the Marketplace if missing."""
    plugin_id = identifier.split(":", 1)[0]
    if plugin_id in installed_plugins(console):
        out(f"plugin {plugin_id}: already installed")
        return
    answer = console.request(
        "POST",
        "/workspaces/current/plugin/install/marketplace",
        {"plugin_unique_identifiers": [identifier]},
    )
    task_id = (answer or {}).get("task_id")
    if not (answer or {}).get("all_installed") and task_id:
        deadline = time.monotonic() + timeout
        while True:
            task = (
                console.request("GET", f"/workspaces/current/plugin/tasks/{task_id}") or {}
            ).get("task") or {}
            status = task.get("status")
            if status == "success":
                break
            if status == "failed":
                messages = "; ".join(
                    str(p.get("message") or "") for p in task.get("plugins") or [] if p
                )
                raise DifyError(f"plugin installation failed: {messages[:300]}")
            if time.monotonic() > deadline:
                raise DifyError(f"plugin installation still {status!r} after {timeout:.0f} s")
            time.sleep(poll)
    out(f"plugin {plugin_id}: installed ({identifier.split('@', 1)[0]})")


def model_credentials(
    *,
    gateway: str,
    token: str,
    upstream: str,
    endpoint_model: str,
    context_size: int,
    max_tokens: int,
    display_name: str,
) -> dict[str, str]:
    """Credentials of an OpenAI-API-compatible model that calls the gateway."""
    return {
        "display_name": display_name,
        "api_key": token,
        "endpoint_url": f"{gateway.rstrip('/')}/{upstream}/v1",
        "endpoint_model_name": endpoint_model,
        "mode": "chat",
        "context_size": str(context_size),
        "max_tokens_to_sample": str(max_tokens),
        # Agents and tool nodes need function calling; streamed tool calls let
        # Dify stream agent answers (the gateway records streams too).
        "function_calling_type": "tool_call",
        "stream_function_calling": "supported",
    }


def _existing_credential(console: Console, model: str) -> tuple[str | None, str | None]:
    """(id of the credential named ``undenia-gateway``, id of the model's current credential)."""
    query = urllib.parse.urlencode({"model": model, "model_type": "llm"})
    try:
        data = console.request(
            "GET", f"/workspaces/current/model-providers/{PROVIDER}/models/credentials?{query}"
        )
    except DifyError:
        return None, None
    current = (data or {}).get("current_credential_id")
    for item in (data or {}).get("available_credentials") or []:
        if item.get("credential_name") == CREDENTIAL_NAME:
            return str(item.get("credential_id")), current
    return None, current


def configure_model(
    console: Console,
    *,
    model: str,
    credentials: dict[str, str],
    set_default: bool,
    out: Callable[[str], None] = print,
) -> None:
    path = f"/workspaces/current/model-providers/{PROVIDER}/models/credentials"
    body: dict[str, Any] = {
        "model": model,
        "model_type": "llm",
        "credentials": credentials,
        "name": CREDENTIAL_NAME,
    }
    credential_id, current = _existing_credential(console, model)
    if credential_id:
        console.request("PUT", path, {**body, "credential_id": credential_id})
        if current != credential_id:
            # Dify refuses to switch to the credential already in use.
            console.request(
                "POST",
                f"{path}/switch",
                {"model": model, "model_type": "llm", "credential_id": credential_id},
            )
        out(f"model {model}: credential {CREDENTIAL_NAME} updated")
    else:
        console.request("POST", path, body)
        out(f"model {model}: added, calls {credentials['endpoint_url']}")
    if set_default:
        console.request(
            "POST",
            "/workspaces/current/default-model",
            {"model_settings": [{"model_type": "llm", "provider": PROVIDER, "model": model}]},
        )
        out(f"model {model}: default system reasoning model")


# --- MCP ------------------------------------------------------------------------


def mcp_providers(console: Console) -> list[dict[str, Any]]:
    """The workspace's MCP servers, ``id`` being the provider's database id.

    ``/workspaces/current/tools/mcp`` returns the server identifier as ``id`` in
    Dify 1.10, which the update and authorization endpoints do not accept.
    """
    data = console.request("GET", "/workspaces/current/tool-providers?type=mcp")
    return [p for p in data or [] if isinstance(p, dict) and p.get("type", "mcp") == "mcp"]


def configure_mcp(
    console: Console,
    *,
    gateway: str,
    token: str,
    server: str,
    identifier: str,
    name: str,
    out: Callable[[str], None] = print,
) -> list[str]:
    """Add or update the MCP server; return the names of its tools."""
    body: dict[str, Any] = {
        "server_url": f"{gateway.rstrip('/')}/mcp/{server}",
        "name": name,
        "icon": "\U0001f9fe",
        "icon_type": "emoji",
        "icon_background": "#E0EAFF",
        "server_identifier": identifier,
        "headers": {"Authorization": f"Bearer {token}"},
        "configuration": {"timeout": 30, "sse_read_timeout": 300},
    }
    existing = next(
        (p for p in mcp_providers(console) if p.get("server_identifier") == identifier), None
    )
    if existing:
        console.request(
            "PUT", "/workspaces/current/tool-provider/mcp", {**body, "provider_id": existing["id"]}
        )
        provider_id = str(existing["id"])
        out(f"MCP server {identifier}: updated")
    else:
        created = console.request("POST", "/workspaces/current/tool-provider/mcp", body) or {}
        provider_id = str(created.get("id") or "")
        out(f"MCP server {identifier}: added, calls {body['server_url']}")
    # Connect through the gateway (Dify marks the server as authorized; Dify
    # 1.10 does not connect when the server is added), then list its tools.
    tools: list[str] = []
    if provider_id:
        answer = console.request(
            "POST", "/workspaces/current/tool-provider/mcp/auth", {"provider_id": provider_id}
        )
        if (answer or {}).get("result") != "success":
            raise DifyError(
                f"MCP server {identifier}: Dify could not connect through the gateway "
                "without an OAuth authorization (check the token and mcp.servers)"
            )
        listed = console.request(
            "GET", f"/workspaces/current/tool-provider/mcp/update/{provider_id}"
        )
        tools = [
            str(t.get("name")) for t in (listed or {}).get("tools") or [] if isinstance(t, dict)
        ]
    out(f"MCP server {identifier}: {len(tools)} tool(s) {', '.join(tools)}".rstrip())
    return tools


# --- traces -------------------------------------------------------------------


def configure_trace(
    console: Console,
    *,
    app_id: str,
    gateway: str,
    token: str,
    service_name: str,
    capture_content: bool,
    out: Callable[[str], None] = print,
) -> None:
    """Export the app's traces to the gateway with Dify's OpenTelemetry provider."""
    body = {
        "tracing_provider": TRACE_PROVIDER,
        "tracing_config": {
            "endpoint": f"{gateway.rstrip('/')}/v1/otlp/traces",
            "headers": json.dumps({"Authorization": f"Bearer {token}"}),
            "service_name": service_name,
        },
    }
    path = f"/apps/{app_id}/trace-config"
    try:
        console.request("POST", path, body)
        verb = "added"
    except DifyError as error:
        if error.status != 400 or "exist" not in f"{error.code} {error}".lower():
            if error.status == 400 and "provider" in f"{error.code} {error}".lower():
                raise DifyError(
                    f"{error} (the OpenTelemetry trace provider needs Dify 1.20 or newer)",
                    error.status,
                    error.code,
                ) from None
            raise
        console.request("PATCH", path, body)
        verb = "updated"
    console.request(
        "POST",
        f"/apps/{app_id}/trace",
        {"enabled": True, "tracing_provider": TRACE_PROVIDER, "capture_content": capture_content},
    )
    content = "with content (hashed by the gateway)" if capture_content else "without content"
    out(f"app {app_id}: OpenTelemetry traces {verb}, {content}, service.name {service_name}")


# --- check --------------------------------------------------------------------


def _origin(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


def check(console: Console, gateway: str) -> list[str]:
    """What bypasses the gateway: models and MCP servers that call elsewhere."""
    problems: list[str] = []
    origin = _origin(gateway)
    providers = (console.request("GET", "/workspaces/current/model-providers") or {}).get(
        "data"
    ) or []
    for provider in providers:
        name = str(provider.get("provider"))
        custom = provider.get("custom_configuration") or {}
        configured = custom.get("status") == "active" or bool(custom.get("custom_models"))
        if name != PROVIDER and configured:
            problems.append(f"model provider {name} is configured and does not use the gateway")
        system = provider.get("system_configuration") or {}
        if name != PROVIDER and system.get("enabled"):
            problems.append(f"model provider {name} uses Dify's hosted credentials")
    if any(str(p.get("provider")) == PROVIDER for p in providers):
        models = (
            console.request("GET", f"/workspaces/current/model-providers/{PROVIDER}/models") or {}
        ).get("data") or []
        for model in models:
            query = urllib.parse.urlencode(
                {"model": model.get("model"), "model_type": model.get("model_type")}
            )
            data = console.request(
                "GET", f"/workspaces/current/model-providers/{PROVIDER}/models/credentials?{query}"
            )
            url = str(((data or {}).get("credentials") or {}).get("endpoint_url") or "")
            if _origin(url) != origin:
                problems.append(f"model {model.get('model')} calls {_origin(url) or 'nothing'}")
    for provider in mcp_providers(console):
        # Dify masks the path of MCP server URLs: only the origin can be compared.
        url = str(provider.get("server_url") or "")
        if _origin(url) != origin:
            problems.append(
                f"MCP server {provider.get('server_identifier')} calls {_origin(url)} directly"
            )
    return problems


# --- command line -------------------------------------------------------------


def _env(name: str, required: bool = True) -> str:
    value = os.environ.get(name, "")
    if required and not value:
        raise DifyError(f"set {name} in the environment")
    return value


def _require_email(email: str | None) -> None:
    if not email:
        raise DifyError("set DIFY_EMAIL or --email")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="configure_dify.py", description=__doc__.split("\n\n")[0] if __doc__ else None
    )
    p.add_argument(
        "--dify",
        default=os.environ.get("DIFY_URL", "http://localhost"),
        help="Dify's console URL as seen from here (default $DIFY_URL or http://localhost)",
    )
    p.add_argument("--email", default=os.environ.get("DIFY_EMAIL"), help="default $DIFY_EMAIL")
    p.add_argument("--timeout", type=float, default=60.0, help="seconds per API call")
    sub = p.add_subparsers(dest="command", required=True)

    def gateway(s: argparse.ArgumentParser) -> None:
        s.add_argument(
            "--gateway",
            default=os.environ.get("UNDENIA_GATEWAY_URL", "http://undenia-gateway:8787"),
            help="the gateway as Dify's containers reach it (default http://undenia-gateway:8787)",
        )

    s = sub.add_parser("setup", help="create the first administrator ($DIFY_PASSWORD)")
    s.add_argument("--name", default="Admin")

    s = sub.add_parser("model", help="add a model that calls the gateway")
    gateway(s)
    s.add_argument("--model", default="gpt-4o-mini", help="model name shown in Dify")
    s.add_argument(
        "--endpoint-model", help="model name sent to the gateway's upstream (default --model)"
    )
    s.add_argument("--upstream", default="openai", help="gateway upstream name (default openai)")
    s.add_argument("--context-size", type=int, default=128000)
    s.add_argument("--max-tokens", type=int, default=4096)
    s.add_argument("--plugin", default=DEFAULT_PLUGIN, help="plugin unique identifier to install")
    s.add_argument("--set-default", action="store_true", help="make it the default model")

    s = sub.add_parser("mcp", help="add an MCP server of the gateway's mcp.servers")
    gateway(s)
    s.add_argument("--server", required=True, help="name in the gateway's mcp.servers")
    s.add_argument("--identifier", help="Dify server identifier (default --server)")
    s.add_argument("--name", help="name shown in Dify (default --server)")

    s = sub.add_parser("trace", help="export an app's traces to the gateway (Dify 1.20+)")
    gateway(s)
    s.add_argument("--app", required=True, help="app id (from the app's URL in Dify)")
    s.add_argument(
        "--service-name",
        help="service.name of the spans, kept as declared_agent_id (default dify-app-<id>)",
    )
    s.add_argument(
        "--no-content",
        action="store_true",
        help="do not send prompts and outputs (events then carry no content hash)",
    )

    s = sub.add_parser("check", help="list models and MCP servers that bypass the gateway")
    gateway(s)
    return p


def run(argv: Sequence[str] | None = None, out: Callable[[str], None] = print) -> int:
    args = parser().parse_args(argv)
    secrets = Secrets()
    try:
        password = _env("DIFY_PASSWORD")
        secrets.add(password)
        _require_email(args.email)
        console = Console(args.dify, secrets, timeout=args.timeout)
        if args.command == "setup":
            created = console.setup(args.email, args.name, password)
            out("administrator created" if created else "Dify is already set up")
            return 0
        token = ""
        if args.command in {"model", "mcp", "trace"}:
            token = _env("UNDENIA_TOKEN")
            secrets.add(token)
        console.login(args.email, password)
        if args.command == "model":
            ensure_plugin(console, args.plugin, out=out)
            credentials = model_credentials(
                gateway=args.gateway,
                token=token,
                upstream=args.upstream,
                endpoint_model=args.endpoint_model or args.model,
                context_size=args.context_size,
                max_tokens=args.max_tokens,
                display_name=f"{args.model} (undenia-gateway)",
            )
            configure_model(
                console,
                model=args.model,
                credentials=credentials,
                set_default=args.set_default,
                out=out,
            )
        elif args.command == "mcp":
            configure_mcp(
                console,
                gateway=args.gateway,
                token=token,
                server=args.server,
                identifier=args.identifier or args.server,
                name=args.name or args.server,
                out=out,
            )
        elif args.command == "trace":
            configure_trace(
                console,
                app_id=args.app,
                gateway=args.gateway,
                token=token,
                service_name=args.service_name or f"dify-app-{args.app}",
                capture_content=not args.no_content,
                out=out,
            )
        else:
            problems = check(console, args.gateway)
            for line in problems:
                out(f"bypass: {line}")
            if problems:
                return 1
            out("nothing bypasses the gateway")
    except DifyError as error:
        print(f"error: {secrets.redact(str(error))}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
