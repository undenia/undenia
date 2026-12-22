# SPDX-License-Identifier: Apache-2.0
"""Install, check and remove the Goose plugin that runs the hook.

The plugin is a directory Goose discovers by itself (Open Plugins layout)::

    ~/.agents/plugins/undenia/          (or <project>/.agents/plugins/undenia/)
    ├── plugin.json                     name, version, marker of this package
    ├── hooks/hooks.json                PostToolUse, PostToolUseFailure (+ PreToolUse)
    └── undenia.json                    endpoint, agent, mode, skipped extensions

``hooks.json`` runs this package with the Python interpreter that installed it
(``python -I -m undenia_goose_hooks hook``), so the hook does not depend on the
``PATH`` of the Goose process, nor import anything from the project directory.
"""

from __future__ import annotations

import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ._config import CONFIG_FILE, ConfigError, HookConfig, load_config, read_token_file
from ._mapping import FAILURE, POST, PRE
from ._version import __version__

__all__ = [
    "MIN_GOOSE_VERSION",
    "PLUGIN_NAME",
    "InstallError",
    "Problem",
    "check_plugin",
    "default_goose_config",
    "default_plugin_dir",
    "gateway_routed_extensions",
    "goose_version",
    "hook_command",
    "hooks_document",
    "install_plugin",
    "plugin_manifest",
    "uninstall_plugin",
]

PLUGIN_NAME = "undenia"
PACKAGE = "undenia-goose-hooks"
MARKER = "x-undenia"
# The first Goose release with plugin hooks (PostToolUse / PostToolUseFailure).
MIN_GOOSE_VERSION = (1, 34, 0)
TOKEN_ENV = "UNDENIA_TOKEN"  # noqa: S105 (a variable name)
VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


class InstallError(Exception):
    """The plugin cannot be installed or removed as asked; nothing was changed."""


@dataclass
class Problem:
    """One finding of :func:`check_plugin`."""

    message: str
    fatal: bool = True


@dataclass
class InstallResult:
    plugin_dir: Path
    written: list[Path] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def default_plugin_dir(env: Mapping[str, str], project: Path | None = None) -> Path:
    """Where Goose looks for user (or project) plugins."""
    if project is not None:
        return project / ".agents" / "plugins" / PLUGIN_NAME
    root = env.get("GOOSE_PATH_ROOT", "")
    if root and Path(root).is_absolute():
        return Path(root) / ".agents" / "plugins" / PLUGIN_NAME
    return Path.home() / ".agents" / "plugins" / PLUGIN_NAME


def default_goose_config(env: Mapping[str, str]) -> Path:
    """Goose's ``config.yaml``, resolved like Goose does."""
    root = env.get("GOOSE_PATH_ROOT", "")
    if root and Path(root).is_absolute():
        return Path(root) / "config" / "config.yaml"
    if sys.platform == "win32":  # pragma: no cover - exercised on Windows only
        return Path(env.get("APPDATA", "~")).expanduser() / "Block" / "goose" / "config.yaml"
    xdg = env.get("XDG_CONFIG_HOME", "")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".config"
    return base / "goose" / "config.yaml"


def hook_command(python: str) -> str:
    """The shell command Goose runs (``sh -c``) for each hook."""
    return f"{shlex.quote(python)} -I -m undenia_goose_hooks hook"


def hooks_document(command: str, config: HookConfig) -> dict[str, Any]:
    """``hooks/hooks.json``: every tool, the hook's own deadline plus a margin."""
    timeout = math.ceil(2 * config.timeout) + 3
    action: dict[str, Any] = {"type": "command", "command": command, "timeout": timeout}
    events = [POST, FAILURE]
    if config.mode == "pre-and-post":
        events.insert(0, PRE)
    hooks: dict[str, Any] = {}
    for event in events:
        entry = dict(action)
        if event == PRE:
            # Explicit: a hook that fails or times out never blocks a tool call.
            entry["on_failure"] = "allow"
        hooks[event] = [{"hooks": [entry]}]
    return {"hooks": hooks}


def plugin_manifest() -> dict[str, Any]:
    return {
        "name": PLUGIN_NAME,
        "version": __version__,
        "description": "Declare Goose's built-in tool calls to Undenia (hashes only)",
        "homepage": "https://undenia.com",
        "license": "Apache-2.0",
        MARKER: {"package": PACKAGE, "version": __version__},
    }


def _load_yaml(path: Path) -> Any:
    import yaml  # noqa: PLC0415 - only the installer needs it

    with path.open("rb") as handle:
        return yaml.safe_load(handle)


def gateway_routed_extensions(goose_config: Path, gateway: str | None = None) -> list[str]:
    """Extension keys whose tool calls already go through ``undenia-gateway``.

    stdio extensions wrapped by ``undenia-gateway mcp-stdio`` and Streamable HTTP
    extensions pointed at the gateway's ``/mcp/<server>`` route (as written by
    ``integrations/goose/setup_goose.py``). Their calls are observed and signed
    by the gateway, so the hook does not declare them a second time.
    """
    try:
        config = _load_yaml(goose_config)
    except FileNotFoundError:
        return []
    except Exception as exc:
        raise InstallError(f"cannot read {goose_config}: {type(exc).__name__}") from exc
    extensions = config.get("extensions") if isinstance(config, dict) else None
    if not isinstance(extensions, dict):
        return []
    routed: list[str] = []
    prefix = f"{gateway.rstrip('/')}/mcp/" if gateway else None
    for key, ext in extensions.items():
        if not isinstance(ext, dict) or not isinstance(key, str):
            continue
        kind = ext.get("type")
        if kind == "stdio":
            cmd = Path(str(ext.get("cmd", ""))).name
            args = ext.get("args") or []
            if cmd in {"undenia-gateway", "undenia-gateway.exe"} and args[:1] == ["mcp-stdio"]:
                routed.append(key)
        elif kind == "streamable_http":
            uri = str(ext.get("uri", ""))
            headers = ext.get("headers") or {}
            if prefix is not None:
                if uri.startswith(prefix):
                    routed.append(key)
            elif "/mcp/" in uri and any(TOKEN_ENV in str(v) for v in headers.values()):
                routed.append(key)
    return routed


def goose_version(goose: str) -> str | None:
    """``goose --version`` as ``X.Y.Z``, or None when it cannot be run."""
    try:
        out = subprocess.run(  # noqa: S603 - the user's own Goose binary
            [goose, "--version"], capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = VERSION_RE.search(out.stdout + out.stderr)
    return ".".join(match.groups()) if match else None


def _version_tuple(version: str) -> tuple[int, int, int] | None:
    match = VERSION_RE.search(version)
    if not match:
        return None
    major, minor, patch = (int(g) for g in match.groups())
    return major, minor, patch


def _atomic_write(path: Path, text: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _is_ours(plugin_dir: Path) -> bool:
    try:
        manifest = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(manifest, dict) and isinstance(manifest.get(MARKER), dict)


def install_plugin(
    plugin_dir: Path,
    config: HookConfig,
    *,
    python: str = sys.executable,
    force: bool = False,
    dry_run: bool = False,
) -> InstallResult:
    """Write the plugin. Refuses to overwrite a directory another plugin owns."""
    result = InstallResult(plugin_dir)
    if plugin_dir.exists() and any(plugin_dir.iterdir()) and not _is_ours(plugin_dir):
        if not force:
            raise InstallError(
                f"{plugin_dir} exists and is not an Undenia plugin (use --force to replace it)"
            )
        result.notes.append(f"replacing {plugin_dir}")
    files = {
        plugin_dir / "plugin.json": (json.dumps(plugin_manifest(), indent=2) + "\n", 0o644),
        plugin_dir / "hooks" / "hooks.json": (
            json.dumps(hooks_document(hook_command(python), config), indent=2) + "\n",
            0o644,
        ),
        plugin_dir / CONFIG_FILE: (json.dumps(config.to_json(), indent=2) + "\n", 0o600),
    }
    for path, (text, mode) in files.items():
        if not dry_run:
            _atomic_write(path, text, mode)
        result.written.append(path)
    return result


def uninstall_plugin(plugin_dir: Path, *, dry_run: bool = False) -> bool:
    """Remove the plugin directory if this package wrote it. False if absent."""
    if not plugin_dir.exists():
        return False
    if not _is_ours(plugin_dir):
        raise InstallError(f"{plugin_dir} is not an Undenia plugin: not removed")
    if not dry_run:
        shutil.rmtree(plugin_dir)
    return True


def _settings_disable(path: Path) -> bool:
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    disabled = settings.get("disabledPlugins") if isinstance(settings, dict) else None
    return isinstance(disabled, list) and PLUGIN_NAME in disabled


def _config_disables(goose_config: Path, plugin_dir: Path) -> bool:
    try:
        config = _load_yaml(goose_config)
    except Exception:
        return False
    plugins = config.get("plugins") if isinstance(config, dict) else None
    if not isinstance(plugins, dict):
        return False
    for key, entry in plugins.items():
        if (
            isinstance(entry, dict)
            and entry.get("enabled") is False
            and Path(str(key)) in {plugin_dir, plugin_dir.resolve()}
        ):
            return True
    return False


def check_plugin(
    plugin_dir: Path,
    env: Mapping[str, str],
    *,
    goose_config: Path | None = None,
    goose_bin: str | None = None,
    project: Path | None = None,
) -> list[Problem]:
    """What would stop the hook from recording; empty when nothing."""
    problems: list[Problem] = []
    if not _is_ours(plugin_dir):
        return [Problem(f"no Undenia plugin in {plugin_dir} (run `undenia-goose-hooks install`)")]
    try:
        hooks = json.loads((plugin_dir / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        rules = hooks["hooks"]
        commands = {
            event: [a.get("command", "") for r in rules.get(event, []) for a in r.get("hooks", [])]
            for event in (POST, FAILURE)
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return [Problem("hooks/hooks.json is missing or invalid")]
    for event, cmds in commands.items():
        if not cmds:
            problems.append(Problem(f"hooks/hooks.json has no {event} hook"))
        for cmd in cmds:
            words = shlex.split(cmd) if cmd else []
            if not words or not Path(words[0]).is_file():
                problems.append(Problem(f"{event}: interpreter {words[:1]} not found"))
    try:
        config = load_config(plugin_dir)
    except ConfigError as exc:
        return [*problems, Problem(f"{CONFIG_FILE}: {exc}")]
    if not (env.get("UNDENIA_ENDPOINT") or config.endpoint):
        problems.append(
            Problem("no endpoint: events go to the local sensor's default socket", fatal=False)
        )
    if not env.get(TOKEN_ENV):
        if config.token_file:
            try:
                read_token_file(config.token_file)
            except (OSError, ConfigError) as exc:
                problems.append(Problem(f"token file: {exc}"))
        elif (env.get("UNDENIA_ENDPOINT") or config.endpoint or "").startswith("https://"):
            problems.append(
                Problem(
                    f"{TOKEN_ENV} is not set here and no token_file is configured: "
                    "Goose must have it in its environment"
                )
            )
    settings = [Path.home() / ".config" / "goose" / "settings.json"]
    root = env.get("GOOSE_PATH_ROOT", "")
    if root and Path(root).is_absolute():
        settings = [Path(root) / ".config" / "goose" / "settings.json"]
    if project is not None:
        settings += [
            project / ".config" / "goose" / n for n in ("settings.json", "settings.local.json")
        ]
    for path in settings:
        if _settings_disable(path):
            problems.append(Problem(f"{path} lists {PLUGIN_NAME!r} in disabledPlugins"))
    goose_config = goose_config or default_goose_config(env)
    if _config_disables(goose_config, plugin_dir):
        problems.append(Problem(f"{goose_config} disables the plugin (plugins: enabled: false)"))
    if goose_bin:
        version = goose_version(goose_bin)
        parsed = _version_tuple(version) if version else None
        if parsed is None:
            problems.append(Problem(f"cannot run {goose_bin} --version", fatal=False))
        elif parsed < MIN_GOOSE_VERSION:
            problems.append(
                Problem(f"Goose {version} has no plugin hooks (1.34.0 or newer is needed)")
            )
        elif config.goose_version and version != config.goose_version:
            problems.append(
                Problem(
                    f"installed for Goose {config.goose_version}, found {version}: "
                    "run install again to update via.version",
                    fatal=False,
                )
            )
    return problems


def describe_versions(version: str | None) -> list[str]:
    """Notes on what this Goose version passes to hooks."""
    parsed = _version_tuple(version) if version else None
    if parsed is None:
        return ["Goose version unknown: 1.34.0 or newer is needed for hooks"]
    if parsed < MIN_GOOSE_VERSION:
        return [f"Goose {version} has no plugin hooks: 1.34.0 or newer is needed"]
    notes: list[str] = []
    if parsed < (1, 48, 0):
        notes.append(f"Goose {version} sends no tool call id: ids are derived (1.48+ sends them)")
    if parsed < (1, 64, 0):
        notes.append(
            f"Goose {version} does not pass tool results to hooks: results are declared "
            "with result_missing (1.64+ passes them)"
        )
    return notes


def split_args(values: Sequence[str]) -> list[str]:
    """``--skip-extension a,b --skip-extension c`` -> ``[a, b, c]``."""
    out: list[str] = []
    for value in values:
        out.extend(v.strip() for v in value.split(",") if v.strip())
    return out
