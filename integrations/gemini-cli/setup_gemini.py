#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Route a Gemini CLI installation through ``undenia-gateway``.

``install`` edits Gemini CLI's ``settings.json`` (by default
``~/.gemini/settings.json``; ``--settings`` for a project or system file):

1. selects the Gemini API key authentication (``security.auth.selectedType =
   "gemini-api-key"``): with ``GOOGLE_GEMINI_BASE_URL`` pointing at the
   gateway's Gemini upstream and the gateway token in ``GEMINI_API_KEY``, every
   model call goes through the gateway (Gemini CLI has no setting for the base
   URL: it is read from the environment only);
2. wraps every stdio MCP server with ``undenia-gateway mcp-stdio`` and points
   the Streamable HTTP or SSE servers named with ``--http`` at the gateway's MCP
   proxy (``/mcp/<server>``). The entries come from
   ``undenia-gateway mcp-config --client gemini``: this script only merges them;
3. turns on Gemini CLI's environment variable redaction, so that the commands
   it runs do not see ``GEMINI_API_KEY`` (the gateway token) and other secrets;
4. turns off the usage statistics Gemini CLI sends to Google directly
   (``privacy.usageStatisticsEnabled``) and the export of prompts in clear
   (``telemetry.logPrompts``);
5. with ``--otel``, exports Gemini CLI's OpenTelemetry traces and logs to the
   gateway's OTLP/gRPC receiver (``otlp.grpc_listen``), authenticated with the
   token read from the environment (``${UNDENIA_GATEWAY_TOKEN}``, expanded by
   Gemini CLI when it loads its settings).

No token is ever written to ``settings.json``: it only names environment
variables or a token file. The previous file is kept as
``settings.json.undenia-backup``; ``restore`` puts it back. ``check`` lists
what still bypasses the gateway and exits with status 1 if anything does.

Standard library only: ``python3 setup_gemini.py ...`` or
``uv run setup_gemini.py ...``.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

AUTH_TYPE = "gemini-api-key"
BASE_URL_ENV = "GOOGLE_GEMINI_BASE_URL"
# Gemini CLI sends it as x-goog-api-key.
MODEL_TOKEN_ENV = "GEMINI_API_KEY"  # noqa: S105 (a variable name)
WRAPPER_TOKEN_ENV = "UNDENIA_GATEWAY_TOKEN"  # noqa: S105 (a variable name)
TOKEN_REF = "${" + WRAPPER_TOKEN_ENV + "}"
BACKUP_SUFFIX = ".undenia-backup"
DEFAULT_GATEWAY = "http://127.0.0.1:8787"
DEFAULT_UPSTREAM = "gemini"
OTLP_GRPC_PORT = 4317
SYSTEM_SETTINGS = Path("/etc/gemini-cli/settings.json")
# Headers that carry a credential for the upstream MCP server: it belongs to
# the gateway (``mcp.servers[].bearer``), never to the agent.
UPSTREAM_HEADERS_TO_DROP = frozenset(
    {"authorization", "x-api-key", "api-key", "x-goog-api-key", "proxy-authorization"}
)
# Keys of a remote MCP server entry that authenticate to the upstream server.
UPSTREAM_FIELDS_TO_DROP = (
    "oauth",
    "authProviderType",
    "targetAudience",
    "targetServiceAccount",
)
# Variables that make Gemini CLI use Google directly (Vertex AI, Google login)
# or hold a Google credential.
PROVIDER_ENV = (
    "GOOGLE_API_KEY",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_GENAI_USE_VERTEXAI",
    "GOOGLE_GENAI_USE_GCA",
    "GOOGLE_VERTEX_BASE_URL",
)

McpConfig = Callable[[list[str]], str]
Settings = dict[str, Any]


class SetupError(Exception):
    """A configuration this script refuses to change."""


@dataclass
class Report:
    """What ``install`` changed and what still bypasses the gateway."""

    wrapped: list[str] = field(default_factory=list)
    proxied: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    unrouted: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out: list[str] = []
        for label, names in (
            ("wrapped with undenia-gateway mcp-stdio", self.wrapped),
            ("proxied by the gateway's MCP endpoint", self.proxied),
            ("already routed through the gateway", self.already),
            ("NOT routed through the gateway", self.unrouted),
        ):
            if names:
                out.append(f"{label}: {', '.join(sorted(names))}")
        out.extend(self.notes)
        return out


def default_settings_path() -> Path:
    """User settings, where Gemini CLI reads them (``~/.gemini/settings.json``)."""
    return Path.home() / ".gemini" / "settings.json"


def system_settings_path(env: Mapping[str, str] | None = None) -> Path:
    """System settings (they override user and project settings)."""
    env = os.environ if env is None else env
    override = env.get("GEMINI_CLI_SYSTEM_SETTINGS_PATH")
    return Path(override) if override else SYSTEM_SETTINGS


def normalize_gateway(url: str) -> str:
    url = url.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise SetupError(f"gateway URL must start with http:// or https://: {url!r}")
    if "@" in url.split("://", 1)[1].split("/", 1)[0]:
        raise SetupError("do not put credentials in a gateway URL; use the gateway token")
    if "?" in url or "#" in url:
        raise SetupError("the gateway URL must not carry a query string or a fragment")
    return url


def default_otlp(gateway: str) -> str:
    """The gateway's OTLP/gRPC listener on the gateway's host (port 4317)."""
    parts = urlsplit(gateway)
    host = parts.hostname or "127.0.0.1"
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}:{OTLP_GRPC_PORT}"


def server_name(key: str) -> str:
    """Gateway server name for a Gemini CLI MCP server: lowercase, ``[a-z0-9_-]``."""
    out = "".join(c if c.isalnum() or c in "-_" else "-" for c in key.lower()).strip("-_")
    if not out:
        raise SetupError(f"cannot derive a gateway server name from {key!r}")
    return out


def strip_json_comments(text: str) -> tuple[str, bool]:
    """Remove ``//`` and ``/* */`` comments outside strings (Gemini CLI accepts them).

    Returns the text and whether a comment was found.
    """
    out: list[str] = []
    i, n, found = 0, len(text), False
    in_string = False
    while i < n:
        c = text[i]
        if in_string:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_string = False
            i += 1
        elif c == '"':
            in_string = True
            out.append(c)
            i += 1
        elif text.startswith("//", i):
            found = True
            end = text.find("\n", i)
            i = n if end < 0 else end
        elif text.startswith("/*", i):
            found = True
            end = text.find("*/", i + 2)
            if end < 0:
                raise SetupError("unterminated /* comment */")
            i = end + 2
        else:
            out.append(c)
            i += 1
    return "".join(out), found


def load_settings(path: Path) -> tuple[Settings, bool]:
    """The settings in ``path`` (empty when missing) and whether it had comments."""
    if not path.exists():
        return {}, False
    raw = path.read_text(encoding="utf-8")
    if not raw.strip():
        return {}, False
    text, had_comments = strip_json_comments(raw)
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise SetupError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise SetupError(f"{path}: the settings must be a JSON object")
    return doc, had_comments


def dumps(doc: Settings) -> str:
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def object_at(doc: Settings, *keys: str) -> dict[str, Any]:
    """The object at ``doc[k1][k2]...``, created when missing."""
    node: dict[str, Any] = doc
    path = ""
    for key in keys:
        path = f"{path}.{key}" if path else key
        child = node.get(key)
        if child is None:
            child = {}
            node[key] = child
        if not isinstance(child, dict):
            raise SetupError(f"settings: '{path}' must be an object")
        node = child
    return node


def get_path(doc: Mapping[str, Any], *keys: str) -> Any:
    node: Any = doc
    for key in keys:
        if not isinstance(node, Mapping):
            return None
        node = node.get(key)
    return node


def is_wrapped(entry: Mapping[str, Any]) -> bool:
    command = Path(str(entry.get("command", ""))).name
    args = list(entry.get("args") or [])
    return command in {"undenia-gateway", "undenia-gateway.exe"} and args[:1] == ["mcp-stdio"]


def remote_url(entry: Mapping[str, Any]) -> str | None:
    """URL of a remote MCP server entry (Streamable HTTP ``httpUrl`` or ``url``)."""
    for key in ("httpUrl", "url"):
        value = entry.get(key)
        if isinstance(value, str):
            return value
    return None


def is_proxied(entry: Mapping[str, Any], gateway: str | None) -> bool:
    url = str(entry.get("httpUrl", ""))
    if gateway is not None:
        return url.startswith(f"{gateway}/mcp/")
    return "/mcp/" in url and any(
        "$" in str(v)
        for k, v in (entry.get("headers") or {}).items()
        if k.lower() == "authorization"
    )


def literal_credentials(headers: Any) -> bool:
    """True when a credential header holds a value instead of a variable reference."""
    if not isinstance(headers, Mapping):
        return False
    return any(
        str(k).lower() in UPSTREAM_HEADERS_TO_DROP and "$" not in str(v) for k, v in headers.items()
    )


def parse_snippet(text: str, name: str) -> Settings:
    """The JSON object printed by ``mcp-config --client gemini`` (comments first)."""
    body = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
    try:
        doc = json.loads(body)
    except ValueError as exc:
        raise SetupError(f"undenia-gateway mcp-config printed invalid JSON: {exc}") from exc
    entry = get_path(doc, "mcpServers", name)
    if not isinstance(entry, dict):
        raise SetupError(f"undenia-gateway mcp-config printed no entry for {name!r}")
    return dict(doc)


def run_mcp_config(gateway_bin: str) -> McpConfig:
    """Call ``undenia-gateway mcp-config`` (the single source of MCP entries)."""

    def call(args: list[str]) -> str:
        exe = shutil.which(gateway_bin) or gateway_bin
        try:
            out = subprocess.run(  # noqa: S603 (fixed program, list arguments)
                [exe, "mcp-config", "--client", "gemini", *args],
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
            )
        except OSError as exc:
            raise SetupError(
                f"cannot run {gateway_bin!r} (install undenia-gateway or pass --gateway-bin): "
                f"{exc.strerror or exc}"
            ) from exc
        if out.returncode != 0:
            raise SetupError(f"undenia-gateway mcp-config failed: {out.stderr.strip()}")
        return out.stdout

    return call


def mcp_servers_of(doc: Mapping[str, Any]) -> dict[str, Any]:
    servers = doc.get("mcpServers")
    if servers is None:
        return {}
    if not isinstance(servers, dict):
        raise SetupError("settings: 'mcpServers' must be an object")
    return servers


def merge_allowed(doc: Settings, snippet: Settings) -> None:
    """Merge the variables the snippet allows through Gemini CLI's redaction."""
    allowed = get_path(snippet, "security", "environmentVariableRedaction", "allowed") or []
    if not allowed:
        return
    redaction = object_at(doc, "security", "environmentVariableRedaction")
    current = [str(v) for v in redaction.get("allowed") or []]
    for name in allowed:
        if str(name) not in current:
            current.append(str(name))
    redaction["allowed"] = current


def wrap_stdio(
    doc: Settings,
    entry: dict[str, Any],
    name: str,
    server: str,
    common: list[str],
    mcp_config: McpConfig,
) -> None:
    env = entry.get("env")
    if env is None:
        env = {}
    if not isinstance(env, dict):
        raise SetupError(f"mcpServers.{name}.env must be an object")
    inline = env.get(WRAPPER_TOKEN_ENV)
    if inline is not None and "$" not in str(inline):
        raise SetupError(f"MCP server {name!r} sets {WRAPPER_TOKEN_ENV} inline; remove it first")
    command = [str(entry["command"]), *[str(a) for a in entry.get("args") or []]]
    snippet = parse_snippet(mcp_config(["--server", server, *common, "--", *command]), server)
    new = snippet["mcpServers"][server]
    entry["command"] = new["command"]
    entry["args"] = new["args"]
    extra_env = new.get("env") or {}
    if extra_env:
        entry["env"] = {**env, **extra_env}
    merge_allowed(doc, snippet)


def proxy_http(
    doc: Settings,
    entry: dict[str, Any],
    name: str,
    server: str,
    common: list[str],
    mcp_config: McpConfig,
    report: Report,
) -> None:
    snippet = parse_snippet(mcp_config(["--server", server, *common]), server)
    new = snippet["mcpServers"][server]
    dropped = [k for k in UPSTREAM_FIELDS_TO_DROP if k in entry]
    for key in UPSTREAM_FIELDS_TO_DROP:
        entry.pop(key, None)
    headers = entry.get("headers")
    kept: dict[str, Any] = {}
    if isinstance(headers, dict):
        found = {str(h).lower() for h in headers} & UPSTREAM_HEADERS_TO_DROP
        kept = {k: v for k, v in headers.items() if str(k).lower() not in UPSTREAM_HEADERS_TO_DROP}
        # Name the removed headers from the constant list, never from the
        # settings, so that nothing read there is printed.
        dropped.extend(f"headers.{h}" for h in sorted(UPSTREAM_HEADERS_TO_DROP) if h in found)
    if dropped:
        report.notes.append(
            f"{name}: removed {', '.join(dropped)}; give the upstream credential to the "
            f"gateway instead (mcp.servers[].bearer for server {server!r})"
        )
    entry.pop("url", None)
    entry.pop("type", None)
    entry["httpUrl"] = new["httpUrl"]
    entry["headers"] = {**kept, **(new.get("headers") or {})}
    merge_allowed(doc, snippet)


def route_mcp_servers(
    doc: Settings,
    gateway: str,
    gateway_bin: str,
    http: dict[str, str],
    skip: set[str],
    rotated_path: str | None,
    mcp_config: McpConfig,
) -> Report:
    """Rewrite ``doc['mcpServers']`` in place and say what was done."""
    report = Report()
    servers = mcp_servers_of(doc)
    unknown = set(http) - set(servers)
    if unknown:
        raise SetupError(f"--http names unknown MCP servers: {', '.join(sorted(unknown))}")
    common = ["--gateway", gateway, "--bin", gateway_bin]
    for name, entry in servers.items():
        if not isinstance(entry, dict):
            raise SetupError(f"settings: mcpServers.{name} must be an object")
        if "command" in entry:
            if is_wrapped(entry):
                report.already.append(name)
            elif name in skip:
                report.unrouted.append(name)
            else:
                stdio_common = common + (["--token-file", rotated_path] if rotated_path else [])
                wrap_stdio(doc, entry, name, server_name(name), stdio_common, mcp_config)
                report.wrapped.append(name)
        elif remote_url(entry) is not None:
            if is_proxied(entry, gateway):
                report.already.append(name)
            elif name in http:
                # Gemini CLI has no headers helper: remote servers always read
                # the token from the environment (no --token-file).
                proxy_http(doc, entry, name, http[name], common, mcp_config, report)
                report.proxied.append(name)
            else:
                report.unrouted.append(name)
        else:
            report.unrouted.append(name)
    for name, server in http.items():
        if name in report.proxied:
            report.notes.append(
                f"{name}: declare it in the gateway configuration: "
                f"mcp.servers: [{{name: {server}, url: <the server's real URL>}}]"
            )
    return report


def set_auth(doc: Settings) -> list[str]:
    auth = object_at(doc, "security", "auth")
    notes = []
    previous = auth.get("selectedType")
    if previous not in (None, AUTH_TYPE):
        notes.append(
            f"security.auth.selectedType was {previous!r}: now {AUTH_TYPE!r} "
            "(the gateway token in GEMINI_API_KEY)"
        )
    auth["selectedType"] = AUTH_TYPE
    if auth.get("enforcedType") not in (None, AUTH_TYPE):
        auth["enforcedType"] = AUTH_TYPE
    return notes


def set_privacy(doc: Settings) -> None:
    object_at(doc, "privacy")["usageStatisticsEnabled"] = False
    object_at(doc, "security", "environmentVariableRedaction")["enabled"] = True


def set_telemetry(doc: Settings, otlp: str | None) -> list[str]:
    """Prompts never exported in clear; traces and logs to the receiver when ``otlp``."""
    notes: list[str] = []
    telemetry = doc.get("telemetry")
    if otlp is None:
        if isinstance(telemetry, dict) and telemetry.get("logPrompts") is not False:
            telemetry["logPrompts"] = False
            if telemetry.get("enabled"):
                notes.append(
                    "telemetry.logPrompts: set to false (Gemini CLI exports prompts, answers, "
                    "tool arguments and results in clear by default)"
                )
        return notes
    telemetry = object_at(doc, "telemetry")
    for key in ("outfile", "useCollector", "useCliAuth"):
        telemetry.pop(key, None)
    telemetry.update(
        {
            "enabled": True,
            "target": "local",
            "otlpEndpoint": otlp,
            "otlpProtocol": "grpc",
            "otlpHeaders": {"Authorization": f"Bearer {TOKEN_REF}"},
            "traces": True,
            "logPrompts": False,
        }
    )
    return notes


def atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        mode = path.stat().st_mode & 0o777
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def parse_http(values: Sequence[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for value in values:
        key, _, server = value.partition("=")
        if not key:
            raise SetupError(f"--http expects NAME or NAME=SERVER, got {value!r}")
        out[key] = server_name(server or key)
    return out


def cmd_install(args: argparse.Namespace, mcp_config: McpConfig | None = None) -> int:
    gateway = normalize_gateway(args.gateway)
    path: Path = args.settings
    doc, had_comments = load_settings(path)
    original = path.read_text(encoding="utf-8") if path.exists() else None
    rotated_path = str(Path(args.rotated_path).expanduser()) if args.rotated_path else None
    otlp = normalize_gateway(args.otlp_endpoint or default_otlp(gateway)) if args.otel else None

    notes = set_auth(doc)
    if args.model:
        object_at(doc, "model")["name"] = args.model
    report = route_mcp_servers(
        doc,
        gateway,
        args.gateway_bin,
        parse_http(args.http),
        set(args.skip),
        rotated_path,
        mcp_config or run_mcp_config(args.gateway_bin),
    )
    set_privacy(doc)
    report.notes.extend(notes)
    report.notes.extend(set_telemetry(doc, otlp))
    if had_comments:
        report.notes.append(f"{path.name}: comments are not kept (see the backup)")
    new_text = dumps(doc)

    if args.dry_run:
        print(f"# would write {path}")
        print(new_text, end="")
    elif new_text != original:
        if path.exists():
            shutil.copy2(path, path.with_name(path.name + BACKUP_SUFFIX))
        atomic_write(path, new_text)
        print(f"wrote {path}")
    else:
        print(f"unchanged {path}")
    for line in report.lines():
        print(line)
    if otlp:
        print(f"enable the gateway's OTLP/gRPC receiver: otlp.grpc_listen (Gemini CLI uses {otlp})")
    if rotated_path:
        print(f"keep {rotated_path} fresh: undenia-gateway token --agent <id> --out {rotated_path}")
    print("in Gemini CLI's environment (the token comes from undenia-gateway token --agent <id>):")
    print(f"  export {BASE_URL_ENV}={gateway}/{args.upstream}")
    print(f"  export {MODEL_TOKEN_ENV}=<gateway token>")
    print(f"  export {WRAPPER_TOKEN_ENV}=<gateway token>")
    return 0


def merge_settings(user: Settings, system: Settings) -> Settings:
    """What Gemini CLI uses: system settings override user settings.

    Objects are merged key by key, except ``mcpServers`` (one entry replaces
    another of the same name); arrays and values are replaced.
    """

    def merge(a: Any, b: Any, key: str = "") -> Any:
        if isinstance(a, dict) and isinstance(b, dict):
            out = dict(a)
            for k, v in b.items():
                out[k] = v if key == "mcpServers" or k not in a else merge(a[k], v, k)
            return out
        return b

    merged: Settings = merge(user, system)
    return merged


def check_settings(doc: Mapping[str, Any], gateway: str | None, *, otel: bool = False) -> list[str]:
    """Problems that let model or tool calls bypass the gateway; empty when none."""
    problems: list[str] = []
    selected = get_path(doc, "security", "auth", "selectedType")
    if selected != AUTH_TYPE:
        problems.append(f"security.auth.selectedType is {selected!r}, not {AUTH_TYPE!r}")
    enforced = get_path(doc, "security", "auth", "enforcedType")
    if enforced not in (None, AUTH_TYPE):
        problems.append(f"security.auth.enforcedType is {enforced!r}, not {AUTH_TYPE!r}")
    allowed_names = get_path(doc, "mcp", "allowed")
    excluded = set(get_path(doc, "mcp", "excluded") or [])
    for name, server in mcp_servers_of(doc).items():
        if not isinstance(server, Mapping):
            problems.append(f"MCP server {name!r} is not an object")
            continue
        if name in excluded or (allowed_names is not None and name not in allowed_names):
            continue
        if "command" in server:
            if not is_wrapped(server):
                problems.append(f"MCP server {name!r} (stdio) is not wrapped by mcp-stdio")
            env = server.get("env") or {}
            if isinstance(env, Mapping) and "$" not in str(env.get(WRAPPER_TOKEN_ENV, "$")):
                problems.append(f"MCP server {name!r} holds the gateway token in clear (env)")
        elif remote_url(server) is not None:
            if not is_proxied(server, gateway):
                problems.append(f"MCP server {name!r} (remote) does not go to the gateway")
            if literal_credentials(server.get("headers")):
                problems.append(f"MCP server {name!r} holds a credential in clear (headers)")
        else:
            problems.append(f"MCP server {name!r} has neither command nor httpUrl")
    telemetry = doc.get("telemetry") or {}
    if telemetry.get("enabled") and telemetry.get("logPrompts") is not False:
        problems.append(
            "telemetry.logPrompts is not false: prompts, answers and tool arguments and results "
            "are exported in clear"
        )
    if literal_credentials(telemetry.get("otlpHeaders")):
        problems.append("telemetry.otlpHeaders holds a credential in clear")
    if otel:
        endpoint = str(telemetry.get("otlpEndpoint", ""))
        if not telemetry.get("enabled") or telemetry.get("outfile"):
            problems.append("telemetry is not enabled, or goes to a file")
        if telemetry.get("otlpProtocol") != "grpc" or not endpoint:
            problems.append("telemetry does not use OTLP/gRPC (the receiver's gRPC listener)")
        elif gateway is not None and urlsplit(endpoint).hostname != urlsplit(gateway).hostname:
            problems.append(f"telemetry.otlpEndpoint is not on the gateway's host ({endpoint})")
        if telemetry.get("traces") is not True:
            problems.append("telemetry.traces is not true: tool spans carry no tool name")
        headers = telemetry.get("otlpHeaders") or {}
        if not any(str(k).lower() == "authorization" for k in headers):
            problems.append("telemetry.otlpHeaders has no Authorization header (gateway token)")
    return problems


def check_env(env: Mapping[str, str], gateway: str | None) -> tuple[list[str], list[str]]:
    """(problems, warnings) about the environment Gemini CLI runs in."""
    problems: list[str] = []
    warnings: list[str] = []
    base = env.get(BASE_URL_ENV, "")
    if not base:
        problems.append(f"{BASE_URL_ENV} is not set: Gemini CLI calls Google directly")
    elif gateway is not None and not base.rstrip("/").startswith(f"{gateway}/"):
        problems.append(f"{BASE_URL_ENV} is not at {gateway}")
    key = env.get(MODEL_TOKEN_ENV, "")
    if not key:
        problems.append(f"{MODEL_TOKEN_ENV} is not set (it holds the gateway token)")
    elif key.startswith("AIza"):
        warnings.append(
            f"{MODEL_TOKEN_ENV} looks like a Google API key: give Gemini CLI the gateway token"
        )
    found = [k for k in PROVIDER_ENV if env.get(k)]
    if found:
        warnings.append(
            f"{', '.join(found)} set: a Google credential or provider switch on this machine "
            "allows calls that skip the gateway"
        )
    return problems, warnings


def cmd_check(args: argparse.Namespace) -> int:
    gateway = normalize_gateway(args.gateway) if args.gateway else None
    user, _ = load_settings(args.settings)
    system_path = system_settings_path()
    system, _ = load_settings(system_path) if args.settings != system_path else ({}, False)
    doc = merge_settings(user, system)
    problems = check_settings(doc, gateway, otel=args.otel)
    warnings: list[str] = []
    if not args.skip_env:
        env_problems, warnings = check_env(os.environ, gateway)
        problems.extend(env_problems)
    if get_path(doc, "security", "environmentVariableRedaction", "enabled") is not True:
        warnings.append(
            "security.environmentVariableRedaction.enabled is not true: commands run by "
            "Gemini CLI can read the gateway token"
        )
    if get_path(doc, "privacy", "usageStatisticsEnabled") is not False:
        warnings.append(
            "privacy.usageStatisticsEnabled is not false: Gemini CLI sends usage statistics "
            "to Google"
        )
    for w in warnings:
        print(f"warning: {w}")
    for p in problems:
        print(f"bypass: {p}")
    if not problems:
        print("every model call and MCP server goes through undenia-gateway")
    return 1 if problems else 0


def cmd_restore(args: argparse.Namespace) -> int:
    path: Path = args.settings
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    if not backup.exists():
        raise SetupError(f"no backup at {backup}")
    os.replace(backup, path)
    print(f"restored {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="setup_gemini.py", description="Route Gemini CLI through undenia-gateway."
    )
    parser.add_argument(
        "--settings",
        type=Path,
        default=None,
        help="settings file (default: ~/.gemini/settings.json; a project's "
        ".gemini/settings.json or the system file also work)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    install = sub.add_parser("install", help="select the gateway and route the MCP servers")
    install.add_argument("--gateway", default=DEFAULT_GATEWAY, help="gateway URL")
    install.add_argument(
        "--upstream", default=DEFAULT_UPSTREAM, help="name of the gateway's Gemini API upstream"
    )
    install.add_argument("--model", default=None, help="default model (sets model.name)")
    install.add_argument(
        "--http",
        action="append",
        default=[],
        metavar="NAME[=SERVER]",
        help="remote MCP server to proxy at /mcp/SERVER (repeatable)",
    )
    install.add_argument(
        "--skip", action="append", default=[], metavar="NAME", help="stdio server to leave"
    )
    install.add_argument(
        "--gateway-bin", default="undenia-gateway", help="undenia-gateway command on this machine"
    )
    install.add_argument(
        "--token-file",
        dest="rotated_path",
        metavar="FILE",
        default=None,
        help="gateway token file kept fresh by a rotation job (read by the stdio MCP wrapper)",
    )
    install.add_argument(
        "--otel",
        action="store_true",
        help="export Gemini CLI's OpenTelemetry traces and logs to the gateway's OTLP/gRPC "
        "receiver",
    )
    install.add_argument(
        "--otlp-endpoint",
        default=None,
        metavar="URL",
        help=f"the gateway's OTLP/gRPC listener (default: the gateway's host, port "
        f"{OTLP_GRPC_PORT})",
    )
    install.add_argument("--dry-run", action="store_true", help="print, write nothing")
    install.set_defaults(func=cmd_install)

    check = sub.add_parser("check", help="list what bypasses the gateway (exit 1 if anything)")
    check.add_argument("--gateway", default=None, help="expected gateway URL")
    check.add_argument(
        "--otel", action="store_true", help="also require the telemetry export to the gateway"
    )
    check.add_argument(
        "--skip-env",
        action="store_true",
        help="check the settings only, not this shell's environment",
    )
    check.set_defaults(func=cmd_check)

    restore = sub.add_parser("restore", help="put back the settings saved by install")
    restore.set_defaults(func=cmd_restore)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.settings is None:
        args.settings = default_settings_path()
    try:
        return int(args.func(args))
    except SetupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
