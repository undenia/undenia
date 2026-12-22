#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# /// script
# requires-python = ">=3.10"
# dependencies = ["pyyaml>=6"]
# ///
"""Route a Goose installation through ``undenia-gateway``.

``install`` does three things in the Goose configuration directory:

1. writes the custom provider ``custom_providers/undenia.json``: an
   OpenAI-compatible provider whose base URL is the gateway and whose API key
   is the gateway token, read from ``UNDENIA_TOKEN``;
2. wraps every stdio extension of ``config.yaml`` with
   ``undenia-gateway mcp-stdio`` (the token is read from
   ``UNDENIA_GATEWAY_TOKEN``), and points the Streamable HTTP extensions named
   with ``--http`` at the gateway's MCP proxy (``/mcp/<server>``), with the
   token in an ``Authorization`` header resolved by Goose from ``UNDENIA_TOKEN``;
3. optionally (``--set-default``) makes ``undenia`` the default provider.

No token is ever written to a file: the files only name environment variables.
The previous ``config.yaml`` is kept next to it (``config.yaml.undenia-backup``)
and ``restore`` puts it back. ``check`` lists what still bypasses the gateway
and exits with status 1 if anything does.

Run it with ``uv run setup_goose.py ...`` (uv installs PyYAML for it) or with
``python3 setup_goose.py ...`` where PyYAML is installed.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PROVIDER_ID = "undenia"
TOKEN_ENV = "UNDENIA_TOKEN"  # noqa: S105 (a variable name)
WRAPPER_TOKEN_ENV = "UNDENIA_GATEWAY_TOKEN"  # noqa: S105
BACKUP_SUFFIX = ".undenia-backup"
DEFAULT_GATEWAY = "http://127.0.0.1:8787"
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_CONTEXT_LIMIT = 128_000
# Extension types that run inside the Goose process: their tool calls never
# leave it as MCP traffic, so the gateway cannot see them.
IN_PROCESS_TYPES = frozenset({"builtin", "platform", "frontend", "inline_python"})
# Platform extensions Goose enables by default when config.yaml does not
# mention them (one Goose version or another, 1.20 to 1.64). They run inside
# Goose: ``developer`` runs shell commands and edits files, ``extensionmanager``
# can enable more extensions at run time.
DEFAULT_IN_PROCESS = (
    "analyze",
    "apps",
    "developer",
    "extensionmanager",
    "scheduler",
    "summon",
    "todo",
    "tom",
)
# Every platform extension Goose knows (1.64); ``--strict`` writes them all as
# disabled when config.yaml does not mention them.
KNOWN_IN_PROCESS = (*DEFAULT_IN_PROCESS, "chatrecall", "code_execution", "summarize")


class SetupError(Exception):
    """A configuration this script refuses to change."""


@dataclass
class Report:
    """What ``install`` changed and what still bypasses the gateway."""

    wrapped: list[str] = field(default_factory=list)
    proxied: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    unrouted: list[str] = field(default_factory=list)
    in_process: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out: list[str] = []
        for label, names in (
            ("wrapped with undenia-gateway mcp-stdio", self.wrapped),
            ("proxied by the gateway's MCP endpoint", self.proxied),
            ("already routed through the gateway", self.already),
            ("NOT routed through the gateway", self.unrouted),
            ("run inside Goose, NOT recorded by the gateway", self.in_process),
        ):
            if names:
                out.append(f"{label}: {', '.join(sorted(names))}")
        out.extend(self.notes)
        return out


def default_config_dir(env: dict[str, str] | None = None) -> Path:
    """Goose's configuration directory, as Goose itself resolves it."""
    env = dict(os.environ) if env is None else env
    root = env.get("GOOSE_PATH_ROOT")
    if root and Path(root).is_absolute():
        return Path(root) / "config"
    if sys.platform == "win32":  # pragma: no cover - exercised on Windows only
        return Path(env.get("APPDATA", "~")).expanduser() / "Block" / "goose" / "config"
    xdg = env.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".config"
    return base / "goose"


def normalize_gateway(url: str) -> str:
    url = url.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise SetupError(f"gateway URL must start with http:// or https://: {url!r}")
    if "@" in url.split("://", 1)[1].split("/", 1)[0]:
        raise SetupError("do not put credentials in the gateway URL; use UNDENIA_TOKEN")
    if "?" in url or "#" in url:
        raise SetupError("the gateway URL must not carry a query string or a fragment")
    return url


def server_name(extension_key: str) -> str:
    """Gateway server name for a Goose extension: lowercase, ``[a-z0-9_-]``."""
    out = "".join(c if c.isalnum() or c in "-_" else "-" for c in extension_key.lower())
    out = out.strip("-_")
    if not out:
        raise SetupError(f"cannot derive a gateway server name from {extension_key!r}")
    return out


def provider_config(gateway: str, upstream: str, models: Sequence[str]) -> dict[str, Any]:
    """The ``custom_providers/undenia.json`` document."""
    return {
        "name": PROVIDER_ID,
        "engine": "openai",
        "display_name": "Undenia gateway",
        "description": "Model calls recorded and signed by undenia-gateway",
        "api_key_env": TOKEN_ENV,
        "base_url": f"{gateway}/{upstream}/v1/chat/completions",
        "models": [{"name": m, "context_limit": DEFAULT_CONTEXT_LIMIT} for m in models],
        "supports_streaming": True,
        "requires_auth": True,
    }


def is_wrapped(ext: dict[str, Any]) -> bool:
    cmd = Path(str(ext.get("cmd", ""))).name
    args = ext.get("args") or []
    return (
        cmd in {"undenia-gateway", "undenia-gateway.exe"}
        and bool(args)
        and (args[0] == "mcp-stdio")
    )


def is_proxied(ext: dict[str, Any], gateway: str | None) -> bool:
    uri = str(ext.get("uri", ""))
    if gateway is not None:
        return uri.startswith(f"{gateway}/mcp/")
    return "/mcp/" in uri and any(TOKEN_ENV in str(v) for v in (ext.get("headers") or {}).values())


def add_env_key(ext: dict[str, Any], key: str) -> None:
    keys = list(ext.get("env_keys") or [])
    if key not in keys:
        keys.append(key)
    ext["env_keys"] = keys


def wrap_stdio(ext: dict[str, Any], key: str, gateway: str, gateway_bin: str) -> None:
    cmd = ext.get("cmd")
    if not cmd:
        raise SetupError(f"stdio extension {key!r} has no cmd")
    envs = ext.get("envs") or ext.get("env") or {}
    if WRAPPER_TOKEN_ENV in envs:
        raise SetupError(f"extension {key!r} sets {WRAPPER_TOKEN_ENV} inline; remove it first")
    ext["args"] = [
        "mcp-stdio",
        "--server",
        server_name(key),
        "--gateway",
        gateway,
        "--",
        str(cmd),
        *[str(a) for a in ext.get("args") or []],
    ]
    ext["cmd"] = gateway_bin
    ext.setdefault("description", "")
    add_env_key(ext, WRAPPER_TOKEN_ENV)


def proxy_http(ext: dict[str, Any], key: str, server: str, gateway: str, report: Report) -> None:
    headers = {str(k): str(v) for k, v in (ext.get("headers") or {}).items()}
    dropped = [h for h in headers if h.lower() in {"authorization", "x-api-key", "api-key"}]
    for h in dropped:
        del headers[h]
    if dropped:
        report.notes.append(
            f"{key}: removed the {', '.join(dropped)} header; give the upstream credential "
            f"to the gateway instead (mcp.servers[].bearer for server {server!r})"
        )
    headers["Authorization"] = f"Bearer ${{{TOKEN_ENV}}}"
    ext["headers"] = headers
    ext["uri"] = f"{gateway}/mcp/{server}"
    ext.setdefault("description", "")
    add_env_key(ext, TOKEN_ENV)


def extensions_of(config: dict[str, Any]) -> dict[str, Any]:
    extensions = config.get("extensions")
    if extensions is None:
        extensions = {}
        config["extensions"] = extensions
    if not isinstance(extensions, dict):
        raise SetupError("config.yaml: 'extensions' must be a mapping")
    return extensions


def disable_in_process(config: dict[str, Any]) -> list[str]:
    """Disable every in-process extension, including Goose's default ones."""
    extensions = extensions_of(config)
    disabled = []
    for key, ext in extensions.items():
        if (
            isinstance(ext, dict)
            and ext.get("type") in IN_PROCESS_TYPES
            and ext.get("enabled", True)
        ):
            ext["enabled"] = False
            disabled.append(key)
    for name in KNOWN_IN_PROCESS:
        if name not in extensions:
            extensions[name] = {
                "type": "platform",
                "name": name,
                "description": "",
                "enabled": False,
                "bundled": True,
            }
            disabled.append(name)
    return disabled


def route_extensions(
    config: dict[str, Any],
    gateway: str,
    gateway_bin: str,
    http: dict[str, str],
    skip: set[str],
) -> Report:
    """Rewrite ``config['extensions']`` in place and say what was done."""
    report = Report()
    extensions = extensions_of(config)
    unknown = set(http) - set(extensions)
    if unknown:
        raise SetupError(f"--http names unknown extensions: {', '.join(sorted(unknown))}")
    for key, ext in extensions.items():
        if not isinstance(ext, dict):
            raise SetupError(f"config.yaml: extension {key!r} must be a mapping")
        kind = ext.get("type")
        enabled = ext.get("enabled", True)
        if kind in IN_PROCESS_TYPES:
            if enabled:
                report.in_process.append(key)
            continue
        if kind == "stdio":
            if is_wrapped(ext):
                report.already.append(key)
            elif key in skip:
                if enabled:
                    report.unrouted.append(key)
            else:
                wrap_stdio(ext, key, gateway, gateway_bin)
                report.wrapped.append(key)
        elif kind == "streamable_http":
            if is_proxied(ext, gateway):
                report.already.append(key)
            elif key in http:
                proxy_http(ext, key, http[key], gateway, report)
                report.proxied.append(key)
            elif enabled:
                report.unrouted.append(key)
        elif enabled:
            report.unrouted.append(key)
    for key, server in http.items():
        if key in report.proxied:
            report.notes.append(
                f"{key}: declare it in the gateway configuration: "
                f"mcp.servers: [{{name: {server}, url: <the server's real URL>}}]"
            )
    return report


def set_default_provider(config: dict[str, Any], model: str) -> None:
    """Make ``undenia`` the default provider, for old and new config layouts."""
    config["GOOSE_PROVIDER"] = PROVIDER_ID
    config["GOOSE_MODEL"] = model
    if "active_provider" in config or "providers" in config:
        config["active_provider"] = PROVIDER_ID
        providers = config.get("providers") or {}
        providers[PROVIDER_ID] = {"enabled": True, "model": model, "configured": True}
        config["providers"] = providers


def load_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise SetupError(f"{path} is not a YAML mapping")
    return data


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


def dump_yaml(config: dict[str, Any]) -> str:
    return yaml.safe_dump(config, sort_keys=False, default_flow_style=False, allow_unicode=True)


def parse_http(values: Sequence[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for value in values:
        key, _, server = value.partition("=")
        if not key:
            raise SetupError(f"--http expects NAME or NAME=SERVER, got {value!r}")
        out[key] = server_name(server or key)
    return out


def cmd_install(args: argparse.Namespace) -> int:
    config_dir: Path = args.config_dir
    gateway = normalize_gateway(args.gateway)
    models = args.model or [DEFAULT_MODEL]
    config_path = config_dir / "config.yaml"
    config = load_config(config_path)
    original = dump_yaml(config) if config_path.exists() else None

    report = route_extensions(
        config, gateway, args.gateway_bin, parse_http(args.http), set(args.skip)
    )
    if args.strict:
        disabled = disable_in_process(config)
        report.in_process = []
        if disabled:
            report.notes.append(f"disabled (run inside Goose): {', '.join(sorted(disabled))}")
    else:
        report.in_process = sorted(
            set(report.in_process)
            | {n for n in DEFAULT_IN_PROCESS if n not in extensions_of(config)}
        )
    if args.set_default:
        set_default_provider(config, models[0])

    provider_path = config_dir / "custom_providers" / f"{PROVIDER_ID}.json"
    provider_text = json.dumps(provider_config(gateway, args.upstream, models), indent=2) + "\n"
    new_config = dump_yaml(config)

    if args.dry_run:
        print(f"# would write {provider_path}")
        print(provider_text, end="")
        print(f"# would write {config_path}")
        print(new_config, end="")
    else:
        atomic_write(provider_path, provider_text)
        if new_config != original:
            if config_path.exists():
                shutil.copy2(config_path, config_path.with_name(config_path.name + BACKUP_SUFFIX))
            atomic_write(config_path, new_config)
        print(f"wrote {provider_path}")
        print(f"wrote {config_path}" if new_config != original else f"unchanged {config_path}")
    for line in report.lines():
        print(line)
    print(
        f"set {TOKEN_ENV} and {WRAPPER_TOKEN_ENV} to the gateway token "
        f"(undenia-gateway token --agent <id>) in Goose's environment"
    )
    return 0


def hooks_plugin_dir(env: dict[str, str] | None = None) -> Path:
    """Where ``undenia-goose-hooks install`` puts the Goose hooks plugin by default."""
    env = dict(os.environ) if env is None else env
    root = env.get("GOOSE_PATH_ROOT")
    base = Path(root) if root and Path(root).is_absolute() else Path.home()
    return base / ".agents" / "plugins" / "undenia"


def has_hooks_plugin(plugin_dir: Path) -> bool:
    """True when ``plugin_dir`` holds the plugin of ``undenia-goose-hooks``."""
    try:
        manifest = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(manifest, dict) and isinstance(manifest.get("x-undenia"), dict)


def check_config(
    config: dict[str, Any], config_dir: Path, gateway: str | None, *, hooks: bool = False
) -> list[str]:
    """Problems that let calls bypass the gateway; empty when none.

    With ``hooks``, extensions that run inside Goose are accepted: the
    ``undenia-goose-hooks`` plugin declares their tool calls (declared
    evidence, not observed by the gateway).
    """
    problems: list[str] = []
    provider = config.get("active_provider") or config.get("GOOSE_PROVIDER")
    env_provider = os.environ.get("GOOSE_PROVIDER")
    effective = env_provider or provider
    if effective != PROVIDER_ID:
        problems.append(f"default provider is {effective!r}, not {PROVIDER_ID!r}")
    if not (config_dir / "custom_providers" / f"{PROVIDER_ID}.json").exists():
        problems.append(f"custom_providers/{PROVIDER_ID}.json is missing")
    extensions = config.get("extensions") or {}
    for name in DEFAULT_IN_PROCESS:
        if name not in extensions and not hooks:
            problems.append(f"extension {name!r} (platform, on by default) runs inside Goose")
    for key, ext in extensions.items():
        if not isinstance(ext, dict) or not ext.get("enabled", True):
            continue
        kind = ext.get("type")
        if kind in IN_PROCESS_TYPES:
            if not hooks:
                problems.append(f"extension {key!r} ({kind}) runs inside Goose: not recorded")
        elif kind == "stdio" and not is_wrapped(ext):
            problems.append(f"extension {key!r} (stdio) is not wrapped by mcp-stdio")
        elif kind == "streamable_http" and not is_proxied(ext, gateway):
            problems.append(f"extension {key!r} (streamable_http) does not go to the gateway")
        elif kind not in {"stdio", "streamable_http"} and kind not in IN_PROCESS_TYPES:
            problems.append(f"extension {key!r} has type {kind!r}: not recorded")
    return problems


def cmd_check(args: argparse.Namespace) -> int:
    gateway = normalize_gateway(args.gateway) if args.gateway else None
    config = load_config(args.config_dir / "config.yaml")
    hooks = False
    extra: list[str] = []
    if args.allow_hooks:
        plugin_dir = args.hooks_plugin_dir or hooks_plugin_dir()
        hooks = has_hooks_plugin(plugin_dir)
        if hooks:
            print(
                f"note: tool calls of extensions running inside Goose are declared by the "
                f"hooks plugin in {plugin_dir} (declared, not observed by the gateway)"
            )
        else:
            extra.append(f"--allow-hooks: no undenia-goose-hooks plugin in {plugin_dir}")
    problems = [*check_config(config, args.config_dir, gateway, hooks=hooks), *extra]
    for p in problems:
        print(f"bypass: {p}")
    if not problems:
        print("every model call and extension goes through undenia-gateway")
    return 1 if problems else 0


def cmd_restore(args: argparse.Namespace) -> int:
    config_path = args.config_dir / "config.yaml"
    backup = config_path.with_name(config_path.name + BACKUP_SUFFIX)
    if not backup.exists():
        raise SetupError(f"no backup at {backup}")
    os.replace(backup, config_path)
    print(f"restored {config_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="setup_goose.py", description="Route Goose through undenia-gateway."
    )
    parser.add_argument(
        "--config-dir",
        type=Path,
        default=None,
        help="Goose configuration directory (default: the one Goose uses)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    install = sub.add_parser("install", help="write the provider and route the extensions")
    install.add_argument("--gateway", default=DEFAULT_GATEWAY, help="gateway URL")
    install.add_argument(
        "--upstream", default="openai", help="name of the gateway's OpenAI-compatible upstream"
    )
    install.add_argument(
        "--model", action="append", help="model offered by the provider (repeatable)"
    )
    install.add_argument(
        "--http",
        action="append",
        default=[],
        metavar="NAME[=SERVER]",
        help="Streamable HTTP extension to proxy at /mcp/SERVER (repeatable)",
    )
    install.add_argument(
        "--skip", action="append", default=[], metavar="NAME", help="stdio extension to leave"
    )
    install.add_argument(
        "--gateway-bin", default="undenia-gateway", help="undenia-gateway command for the wrapper"
    )
    install.add_argument(
        "--set-default", action="store_true", help="make undenia the default provider"
    )
    install.add_argument(
        "--strict",
        action="store_true",
        help="disable the extensions that run inside Goose (developer, extensionmanager...)",
    )
    install.add_argument("--dry-run", action="store_true", help="print, write nothing")
    install.set_defaults(func=cmd_install)

    check = sub.add_parser("check", help="list what bypasses the gateway (exit 1 if anything)")
    check.add_argument("--gateway", default=None, help="expected gateway URL")
    check.add_argument(
        "--allow-hooks",
        action="store_true",
        help="accept in-process extensions when the undenia-goose-hooks plugin declares them",
    )
    check.add_argument(
        "--hooks-plugin-dir",
        type=Path,
        default=None,
        help="the hooks plugin directory (default: ~/.agents/plugins/undenia)",
    )
    check.set_defaults(func=cmd_check)

    restore = sub.add_parser("restore", help="put back the config.yaml saved by install")
    restore.set_defaults(func=cmd_restore)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.config_dir is None:
        args.config_dir = default_config_dir()
    try:
        return int(args.func(args))
    except (SetupError, yaml.YAMLError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
