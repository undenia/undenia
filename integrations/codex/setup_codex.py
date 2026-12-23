#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# /// script
# requires-python = ">=3.11"
# dependencies = ["tomlkit>=0.13"]
# ///
"""Route a Codex CLI installation through ``undenia-gateway``.

``install`` edits Codex's ``config.toml`` (``$CODEX_HOME/config.toml``, by
default ``~/.codex/config.toml``), keeping its comments and layout:

1. declares the provider ``undenia`` (``[model_providers.undenia]``: the
   gateway's OpenAI-compatible upstream, Responses API, key read from
   ``UNDENIA_TOKEN``) and makes it the default ``model_provider``;
2. wraps every stdio MCP server with ``undenia-gateway mcp-stdio`` and points
   the Streamable HTTP servers named with ``--http`` at the gateway's MCP
   proxy (``/mcp/<server>``). The entries come from
   ``undenia-gateway mcp-config --client codex``: this script only merges them;
3. hides the gateway token from the commands Codex runs
   (``[shell_environment_policy] exclude = ["UNDENIA_*"]``: by default Codex
   passes its whole environment, secrets included, to shell commands);
4. turns off Codex's built-in metrics export (``[otel] metrics_exporter``),
   which would otherwise reach OpenAI's analytics endpoint directly;
5. with ``--otel``, exports Codex's OpenTelemetry traces and log events to
   the gateway's receiver (``/v1/otlp/traces`` and ``/v1/otlp/logs``),
   authenticated by a headers helper that reads a token file (Codex cannot
   expand variables in OTel headers). The receiver turns each tool call
   Codex makes, built-in ones included, into ``mcp.call`` / ``mcp.result``
   events; the log events give the hashes of the tool arguments and outputs
   (hashed on arrival, never stored).

No token is ever written to ``config.toml``: it only names environment
variables or a token file. The previous file is kept as
``config.toml.undenia-backup``; ``restore`` puts it back. ``check`` lists what
still bypasses the gateway and exits with status 1 if anything does.

Run it with ``uv run setup_codex.py ...`` (uv installs tomlkit for it) or with
``python3 setup_codex.py ...`` where tomlkit is installed.
"""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.exceptions import TOMLKitError
from tomlkit.items import Table

PROVIDER_ID = "undenia"
TOKEN_ENV = "UNDENIA_TOKEN"  # noqa: S105 (a variable name)
WRAPPER_TOKEN_ENV = "UNDENIA_GATEWAY_TOKEN"  # noqa: S105
BACKUP_SUFFIX = ".undenia-backup"
DEFAULT_GATEWAY = "http://127.0.0.1:8787"
TRACES_PATH = "/v1/otlp/traces"
LOGS_PATH = "/v1/otlp/logs"
# Headers that carry a credential for the upstream MCP server: it belongs to
# the gateway (``mcp.servers[].bearer``), never to the agent.
UPSTREAM_HEADERS_TO_DROP = frozenset(
    {"authorization", "x-api-key", "api-key", "proxy-authorization"}
)
# Keys of an HTTP MCP server entry that send a credential.
UPSTREAM_FIELDS_TO_DROP = (
    "bearer_token_env_var",
    "http_headers_helper",
    "http_headers_helper_env_vars",
)
# Providers built into Codex that call a model directly.
BUILTIN_PROVIDERS = ("openai", "oss", "ollama", "lmstudio", "amazon-bedrock")
# Pattern that keeps the gateway token out of the environment of shell commands.
TOKEN_ENV_PATTERN = "UNDENIA_*"  # noqa: S105 (a pattern of variable names)

McpConfig = Callable[[list[str]], str]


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


def default_codex_home(env: dict[str, str] | None = None) -> Path:
    """Codex's home directory, as Codex resolves it (``CODEX_HOME`` or ``~/.codex``)."""
    env = dict(os.environ) if env is None else env
    home = env.get("CODEX_HOME")
    if home:
        return Path(home).expanduser()
    return Path.home() / ".codex"


def normalize_gateway(url: str) -> str:
    url = url.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise SetupError(f"gateway URL must start with http:// or https://: {url!r}")
    if "@" in url.split("://", 1)[1].split("/", 1)[0]:
        raise SetupError("do not put credentials in the gateway URL; use UNDENIA_TOKEN")
    if "?" in url or "#" in url:
        raise SetupError("the gateway URL must not carry a query string or a fragment")
    return url


def server_name(key: str) -> str:
    """Gateway server name for a Codex MCP server: lowercase, ``[a-z0-9_-]``."""
    out = "".join(c if c.isalnum() or c in "-_" else "-" for c in key.lower()).strip("-_")
    if not out:
        raise SetupError(f"cannot derive a gateway server name from {key!r}")
    return out


def provider_entry(gateway: str, upstream: str) -> Table:
    t = tomlkit.table()
    t["name"] = "Undenia gateway"
    t["base_url"] = f"{gateway}/{upstream}/v1"
    t["env_key"] = TOKEN_ENV
    t["wire_api"] = "responses"
    return t


def is_wrapped(entry: Any) -> bool:
    command = Path(str(entry.get("command", ""))).name
    args = list(entry.get("args") or [])
    return command in {"undenia-gateway", "undenia-gateway.exe"} and args[:1] == ["mcp-stdio"]


def is_proxied(entry: Any, gateway: str | None) -> bool:
    url = str(entry.get("url", ""))
    if gateway is not None:
        return url.startswith(f"{gateway}/mcp/")
    return "/mcp/" in url and (
        entry.get("bearer_token_env_var") is not None
        or "mcp-headers" in str(entry.get("http_headers_helper", ""))
    )


def parse_snippet(text: str, name: str) -> dict[str, Any]:
    """The ``[mcp_servers.<name>]`` table printed by ``mcp-config --client codex``."""
    try:
        doc = tomlkit.parse(text).unwrap()
    except TOMLKitError as exc:
        raise SetupError(f"undenia-gateway mcp-config printed invalid TOML: {exc}") from exc
    entry = (doc.get("mcp_servers") or {}).get(name)
    if not isinstance(entry, dict):
        raise SetupError(f"undenia-gateway mcp-config printed no entry for {name!r}")
    return dict(entry)


def run_mcp_config(gateway_bin: str) -> McpConfig:
    """Call ``undenia-gateway mcp-config`` (the single source of MCP entries)."""

    def call(args: list[str]) -> str:
        exe = shutil.which(gateway_bin) or gateway_bin
        try:
            out = subprocess.run(  # noqa: S603 (fixed program, list arguments)
                [exe, "mcp-config", "--client", "codex", *args],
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


def mcp_servers_of(doc: Any) -> Any:
    servers = doc.get("mcp_servers")
    if servers is None:
        return {}
    if not isinstance(servers, dict):
        raise SetupError("config.toml: 'mcp_servers' must be a table")
    return servers


def wrap_stdio(
    entry: Any, name: str, server: str, common: list[str], mcp_config: McpConfig
) -> None:
    env = entry.get("env") or {}
    if WRAPPER_TOKEN_ENV in env:
        raise SetupError(f"MCP server {name!r} sets {WRAPPER_TOKEN_ENV} inline; remove it first")
    command = [str(entry["command"]), *[str(a) for a in entry.get("args") or []]]
    snippet = parse_snippet(mcp_config(["--server", server, *common, "--", *command]), server)
    entry["command"] = snippet["command"]
    entry["args"] = snippet["args"]
    names = [str(v) for v in entry.get("env_vars") or []]
    for extra in snippet.get("env_vars") or []:
        if extra not in names:
            names.append(str(extra))
    if names:
        entry["env_vars"] = names


def proxy_http(
    entry: Any, name: str, server: str, common: list[str], mcp_config: McpConfig, report: Report
) -> None:
    snippet = parse_snippet(mcp_config(["--server", server, *common]), server)
    dropped = [k for k in UPSTREAM_FIELDS_TO_DROP if k in entry]
    for table_key in ("http_headers", "env_http_headers"):
        headers = entry.get(table_key)
        if not isinstance(headers, dict):
            continue
        found = {str(h).lower() for h in headers} & UPSTREAM_HEADERS_TO_DROP
        for header in [h for h in headers if str(h).lower() in UPSTREAM_HEADERS_TO_DROP]:
            del headers[header]
        # Name the removed headers from the constant list (lowercase), never
        # from the configuration, so that nothing read there is printed.
        dropped.extend(
            f"{table_key}.{name}" for name in sorted(UPSTREAM_HEADERS_TO_DROP) if name in found
        )
        if not headers:
            del entry[table_key]
    for key in UPSTREAM_FIELDS_TO_DROP:
        if key in entry:
            del entry[key]
    if dropped:
        report.notes.append(
            f"{name}: removed {', '.join(dropped)}; give the upstream credential to the "
            f"gateway instead (mcp.servers[].bearer for server {server!r})"
        )
    for key, value in snippet.items():
        entry[key] = value


def route_mcp_servers(
    doc: Any,
    gateway: str,
    gateway_bin: str,
    http: dict[str, str],
    skip: set[str],
    rotated_path: str | None,
    mcp_config: McpConfig,
) -> Report:
    """Rewrite ``doc['mcp_servers']`` in place and say what was done."""
    report = Report()
    servers = mcp_servers_of(doc)
    unknown = set(http) - set(servers)
    if unknown:
        raise SetupError(f"--http names unknown MCP servers: {', '.join(sorted(unknown))}")
    common = ["--gateway", gateway, "--bin", gateway_bin]
    if rotated_path:
        common += ["--token-file", rotated_path]
    for name, entry in servers.items():
        if not isinstance(entry, dict):
            raise SetupError(f"config.toml: mcp_servers.{name} must be a table")
        enabled = entry.get("enabled", True)
        if "command" in entry:
            if is_wrapped(entry):
                report.already.append(name)
            elif name in skip:
                if enabled:
                    report.unrouted.append(name)
            else:
                wrap_stdio(entry, name, server_name(name), common, mcp_config)
                report.wrapped.append(name)
        elif "url" in entry:
            if is_proxied(entry, gateway):
                report.already.append(name)
            elif name in http:
                proxy_http(entry, name, http[name], common, mcp_config, report)
                report.proxied.append(name)
            elif enabled:
                report.unrouted.append(name)
        elif enabled:
            report.unrouted.append(name)
    for name, server in http.items():
        if name in report.proxied:
            report.notes.append(
                f"{name}: declare it in the gateway configuration: "
                f"mcp.servers: [{{name: {server}, url: <the server's real URL>}}]"
            )
    return report


def table_of(doc: Any, key: str) -> Any:
    t = doc.get(key)
    if t is None:
        t = tomlkit.table()
        doc[key] = t
    if not isinstance(t, dict):
        raise SetupError(f"config.toml: '{key}' must be a table")
    return t


def set_provider(doc: Any, gateway: str, upstream: str, model: str | None) -> None:
    doc["model_provider"] = PROVIDER_ID
    if model:
        doc["model"] = model
    providers = table_of(doc, "model_providers")
    providers[PROVIDER_ID] = provider_entry(gateway, upstream)


def hide_token(doc: Any) -> None:
    """Keep ``UNDENIA_*`` variables out of the commands Codex runs."""
    policy = table_of(doc, "shell_environment_policy")
    exclude = [str(p) for p in policy.get("exclude") or []]
    if TOKEN_ENV_PATTERN not in exclude:
        exclude.append(TOKEN_ENV_PATTERN)
    policy["exclude"] = exclude


def token_hidden(doc: Any) -> bool:
    policy = doc.get("shell_environment_policy") or {}
    return TOKEN_ENV_PATTERN in (policy.get("exclude") or []) and not any(
        str(p).upper().startswith("UNDENIA") for p in policy.get("include_only") or []
    )


def set_otel(
    doc: Any, gateway: str, gateway_bin: str, rotated_path: str | None, traces: bool
) -> list[str]:
    """Metrics off; traces to the gateway's receiver when ``traces``. Returns notes."""
    notes: list[str] = []
    otel = table_of(doc, "otel")
    otel["metrics_exporter"] = "none"
    if otel.get("log_user_prompt") is True:
        otel["log_user_prompt"] = False
        notes.append("otel.log_user_prompt: set to false (it exports prompts in clear)")
    exporter = otel.get("exporter")
    if traces:
        if not rotated_path:
            raise SetupError(
                "--otel needs --token-file: Codex does not expand variables in OTel headers, "
                "so the token is read from a file by `undenia-gateway mcp-headers`"
            )
        logs_endpoint = f"{gateway}{LOGS_PATH}"
        if exporter not in (None, "none") and exporter_endpoint(exporter) != logs_endpoint:
            notes.append(
                "otel.exporter (logs): replaced by the gateway's receiver (it was "
                f"{exporter_endpoint(exporter) or exporter!r}); Codex has one log exporter"
            )
        otel["exporter"] = otlp_http(logs_endpoint)
        otel["trace_exporter"] = otlp_http(f"{gateway}{TRACES_PATH}")
        otel["headers_helper"] = shlex.join(
            [gateway_bin, "mcp-headers", "--token-file", rotated_path]
        )
    elif exporter not in (None, "none") and not str(exporter_endpoint(exporter)).endswith(
        LOGS_PATH
    ):
        notes.append(
            "otel.exporter (logs) is set: Codex log events carry tool arguments and outputs "
            "in clear; send them only to the gateway's receiver (--otel) or a collector you trust"
        )
    return notes


def otlp_http(endpoint: str) -> Any:
    """``{otlp-http = {endpoint = ..., protocol = "binary"}}`` as an inline table."""
    exporter_table = tomlkit.inline_table()
    http = tomlkit.inline_table()
    http["endpoint"] = endpoint
    http["protocol"] = "binary"
    exporter_table["otlp-http"] = http
    return exporter_table


def exporter_endpoint(exporter: Any) -> str:
    """Endpoint of an ``otlp-http`` exporter table, else ``""``."""
    if not isinstance(exporter, dict):
        return ""
    return str((exporter.get("otlp-http") or {}).get("endpoint", ""))


def load_doc(path: Path) -> Any:
    if not path.exists():
        return tomlkit.document()
    try:
        return tomlkit.parse(path.read_text(encoding="utf-8"))
    except TOMLKitError as exc:
        raise SetupError(f"{path} is not valid TOML: {exc}") from exc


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
    config_path: Path = args.codex_home / "config.toml"
    doc = load_doc(config_path)
    original = tomlkit.dumps(doc) if config_path.exists() else None
    rotated_path = str(Path(args.rotated_path).expanduser()) if args.rotated_path else None

    set_provider(doc, gateway, args.upstream, args.model)
    report = route_mcp_servers(
        doc,
        gateway,
        args.gateway_bin,
        parse_http(args.http),
        set(args.skip),
        rotated_path,
        mcp_config or run_mcp_config(args.gateway_bin),
    )
    hide_token(doc)
    report.notes.extend(set_otel(doc, gateway, args.gateway_bin, rotated_path, args.otel))
    report.notes.extend(f"profile {p}: {why}" for p, why in profile_bypasses(doc))
    new_text = tomlkit.dumps(doc)

    if args.dry_run:
        print(f"# would write {config_path}")
        print(new_text, end="")
    elif new_text != original:
        if config_path.exists():
            shutil.copy2(config_path, config_path.with_name(config_path.name + BACKUP_SUFFIX))
        atomic_write(config_path, new_text)
        print(f"wrote {config_path}")
    else:
        print(f"unchanged {config_path}")
    for line in report.lines():
        print(line)
    if rotated_path:
        print(f"keep {rotated_path} fresh: undenia-gateway token --agent <id> --out {rotated_path}")
    print(
        f"set {TOKEN_ENV} (model calls) and {WRAPPER_TOKEN_ENV} (MCP servers) to the gateway "
        f"token (undenia-gateway token --agent <id>) in Codex's environment"
    )
    return 0


def profile_bypasses(doc: Any) -> list[tuple[str, str]]:
    out = []
    profiles = doc.get("profiles") or {}
    for name, profile in profiles.items():
        if isinstance(profile, dict):
            provider = profile.get("model_provider")
            if provider is not None and provider != PROVIDER_ID:
                out.append((name, f"selects model_provider {provider!r}, not {PROVIDER_ID!r}"))
    return out


def check_config(doc: Any, gateway: str | None, *, otel: bool = False) -> list[str]:
    """Problems that let model or tool calls bypass the gateway; empty when none."""
    problems: list[str] = []
    provider = doc.get("model_provider", "openai")
    if provider != PROVIDER_ID:
        problems.append(f"model_provider is {provider!r}, not {PROVIDER_ID!r}")
    entry = (doc.get("model_providers") or {}).get(PROVIDER_ID)
    if not isinstance(entry, dict):
        problems.append(f"[model_providers.{PROVIDER_ID}] is missing")
    else:
        base_url = str(entry.get("base_url", ""))
        if gateway is not None and not base_url.startswith(f"{gateway}/"):
            problems.append(f"model_providers.{PROVIDER_ID}.base_url is not at {gateway}")
        if entry.get("env_key") != TOKEN_ENV:
            problems.append(f"model_providers.{PROVIDER_ID}.env_key is not {TOKEN_ENV}")
        for key in ("experimental_bearer_token", "http_headers"):
            if key in entry:
                problems.append(f"model_providers.{PROVIDER_ID}.{key} holds a credential in clear")
    problems.extend(f"profile {p} {why}" for p, why in profile_bypasses(doc))
    for name, server in mcp_servers_of(doc).items():
        if not isinstance(server, dict) or not server.get("enabled", True):
            continue
        if "command" in server:
            if not is_wrapped(server):
                problems.append(f"MCP server {name!r} (stdio) is not wrapped by mcp-stdio")
        elif "url" in server:
            if not is_proxied(server, gateway):
                problems.append(f"MCP server {name!r} (HTTP) does not go to the gateway")
        else:
            problems.append(f"MCP server {name!r} has neither command nor url")
    otel_table = doc.get("otel") or {}
    if otel_table.get("log_user_prompt") is True:
        problems.append("otel.log_user_prompt is true: prompts are exported in clear")
    if otel:
        for key, path, what in (
            ("trace_exporter", TRACES_PATH, "traces"),
            ("exporter", LOGS_PATH, "log events"),
        ):
            endpoint = exporter_endpoint(otel_table.get(key))
            if not endpoint.endswith(path) or (
                gateway is not None and not endpoint.startswith(f"{gateway}/")
            ):
                problems.append(f"otel.{key} does not send {what} to the gateway's receiver")
        if "mcp-headers" not in str(otel_table.get("headers_helper", "")):
            problems.append("otel.headers_helper does not read the gateway token file")
    return problems


def cmd_check(args: argparse.Namespace) -> int:
    gateway = normalize_gateway(args.gateway) if args.gateway else None
    doc = load_doc(args.codex_home / "config.toml").unwrap()
    problems = check_config(doc, gateway, otel=args.otel)
    env_provider_keys = [k for k in ("OPENAI_API_KEY", "CODEX_API_KEY") if os.environ.get(k)]
    if env_provider_keys:
        print(
            f"warning: {', '.join(env_provider_keys)} is set: a provider key on this machine "
            f"allows calls that skip the gateway"
        )
    if not token_hidden(doc):
        print(
            f"warning: shell_environment_policy does not exclude {TOKEN_ENV_PATTERN}: "
            "commands run by Codex can read the gateway token"
        )
    if (doc.get("otel") or {}).get("metrics_exporter") != "none":
        print("warning: otel.metrics_exporter is not 'none': Codex sends metrics to OpenAI")
    for p in problems:
        print(f"bypass: {p}")
    if not problems:
        print("every model call and MCP server goes through undenia-gateway")
    return 1 if problems else 0


def cmd_restore(args: argparse.Namespace) -> int:
    config_path = args.codex_home / "config.toml"
    backup = config_path.with_name(config_path.name + BACKUP_SUFFIX)
    if not backup.exists():
        raise SetupError(f"no backup at {backup}")
    os.replace(backup, config_path)
    print(f"restored {config_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="setup_codex.py", description="Route Codex CLI through undenia-gateway."
    )
    parser.add_argument(
        "--codex-home",
        type=Path,
        default=None,
        help="Codex home directory (default: $CODEX_HOME or ~/.codex)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    install = sub.add_parser("install", help="declare the provider and route the MCP servers")
    install.add_argument("--gateway", default=DEFAULT_GATEWAY, help="gateway URL")
    install.add_argument(
        "--upstream", default="openai", help="name of the gateway's OpenAI-compatible upstream"
    )
    install.add_argument("--model", default=None, help="default model (sets `model`)")
    install.add_argument(
        "--http",
        action="append",
        default=[],
        metavar="NAME[=SERVER]",
        help="Streamable HTTP MCP server to proxy at /mcp/SERVER (repeatable)",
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
        help="gateway token file kept fresh by a rotation job (used by the MCP wrapper, the "
        "MCP headers helper and the OTel headers helper)",
    )
    install.add_argument(
        "--otel",
        action="store_true",
        help="export Codex's OpenTelemetry traces and log events to the gateway's receiver "
        "(needs --token-file)",
    )
    install.add_argument("--dry-run", action="store_true", help="print, write nothing")
    install.set_defaults(func=cmd_install)

    check = sub.add_parser("check", help="list what bypasses the gateway (exit 1 if anything)")
    check.add_argument("--gateway", default=None, help="expected gateway URL")
    check.add_argument(
        "--otel",
        action="store_true",
        help="also require the trace and log exports to the gateway",
    )
    check.set_defaults(func=cmd_check)

    restore = sub.add_parser("restore", help="put back the config.toml saved by install")
    restore.set_defaults(func=cmd_restore)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.codex_home is None:
        args.codex_home = default_codex_home()
    try:
        return int(args.func(args))
    except SetupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
