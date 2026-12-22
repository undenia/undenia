# SPDX-License-Identifier: Apache-2.0
"""The plugin's configuration file (``<plugin root>/undenia.json``).

The file never holds the token: it comes from ``UNDENIA_TOKEN`` in Goose's
environment or from a ``token_file`` readable by its owner only.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, cast

from ._mapping import MODES, Mode

__all__ = [
    "CONFIG_FILE",
    "ConfigError",
    "HookConfig",
    "default_log_file",
    "default_state_dir",
    "load_config",
    "parse_config",
    "read_token_file",
    "resolve_token",
]

CONFIG_FILE = "undenia.json"
CONFIG_VERSION = 1
DEFAULT_AGENT_ID = "goose"
DEFAULT_AGENT_NAME = "Goose"
DEFAULT_TIMEOUT = 2.0
MAX_TIMEOUT = 20.0
MAX_CONFIG_BYTES = 64 * 1024
MAX_TOKEN_BYTES = 16 * 1024


class ConfigError(ValueError):
    """The configuration file is missing a member, has a wrong type or is unreadable."""


@dataclass(frozen=True)
class HookConfig:
    """What the hook needs, besides the token."""

    endpoint: str | None = None
    agent_id: str = DEFAULT_AGENT_ID
    agent_name: str = DEFAULT_AGENT_NAME
    mode: Mode = "post"
    skip_extensions: tuple[str, ...] = field(default_factory=tuple)
    goose_version: str | None = None
    timeout: float = DEFAULT_TIMEOUT
    token_file: str | None = None
    log_file: str | None = None

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["skip_extensions"] = list(self.skip_extensions)
        return {"v": CONFIG_VERSION, **{k: v for k, v in data.items() if v is not None}}


def _opt_str(data: Mapping[str, Any], key: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"`{key}` must be a non-empty string")
    return value.strip()


def parse_config(data: object) -> HookConfig:
    """Validate the JSON object of ``undenia.json``."""
    if not isinstance(data, Mapping):
        raise ConfigError("the configuration must be a JSON object")
    if data.get("v", CONFIG_VERSION) != CONFIG_VERSION:
        raise ConfigError(f"unsupported configuration version {data.get('v')!r}")
    mode = data.get("mode", "post")
    if mode not in MODES:
        raise ConfigError(f"`mode` must be one of {', '.join(MODES)}")
    skip = data.get("skip_extensions", [])
    if not isinstance(skip, list) or not all(isinstance(s, str) and s for s in skip):
        raise ConfigError("`skip_extensions` must be a list of extension names")
    timeout = data.get("timeout", DEFAULT_TIMEOUT)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not 0 < timeout <= MAX_TIMEOUT
    ):
        raise ConfigError(f"`timeout` must be a number of seconds in (0, {MAX_TIMEOUT:g}]")
    endpoint = _opt_str(data, "endpoint")
    if endpoint and not endpoint.startswith(("https://", "unix://", "pipe://")):
        raise ConfigError("`endpoint` must start with https://, unix:// or pipe://")
    return HookConfig(
        endpoint=endpoint,
        agent_id=_opt_str(data, "agent_id") or DEFAULT_AGENT_ID,
        agent_name=_opt_str(data, "agent_name") or DEFAULT_AGENT_NAME,
        mode=cast(Mode, mode),
        skip_extensions=tuple(dict.fromkeys(skip)),
        goose_version=_opt_str(data, "goose_version"),
        timeout=float(timeout),
        token_file=_opt_str(data, "token_file"),
        log_file=_opt_str(data, "log_file"),
    )


def load_config(plugin_root: Path) -> HookConfig:
    """Read ``<plugin_root>/undenia.json``; defaults when the file does not exist."""
    path = plugin_root / CONFIG_FILE
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_CONFIG_BYTES + 1)
    except FileNotFoundError:
        return HookConfig()
    except OSError as exc:
        raise ConfigError(f"cannot read {CONFIG_FILE}: {type(exc).__name__}") from exc
    if len(raw) > MAX_CONFIG_BYTES:
        raise ConfigError(f"{CONFIG_FILE} is larger than {MAX_CONFIG_BYTES} bytes")
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{CONFIG_FILE} is not valid JSON") from exc
    return parse_config(data)


def read_token_file(path: str) -> str:
    """The token in ``path``; refused when the file is readable by others (POSIX)."""
    file = Path(path).expanduser()
    info = file.stat()
    if os.name == "posix" and info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise ConfigError("the token file must be readable by its owner only (chmod 600)")
    with file.open("rb") as handle:
        raw = handle.read(MAX_TOKEN_BYTES + 1)
    if len(raw) > MAX_TOKEN_BYTES:
        raise ConfigError("the token file is too large")
    token = raw.decode("utf-8").strip()
    if not token:
        raise ConfigError("the token file is empty")
    return token


def resolve_token(config: HookConfig, env: Mapping[str, str]) -> str | None:
    """``UNDENIA_TOKEN`` from the environment, else the token file, else None."""
    token = env.get("UNDENIA_TOKEN", "").strip()
    if token:
        return token
    if config.token_file:
        return read_token_file(config.token_file)
    return None


def default_state_dir(env: Mapping[str, str]) -> Path:
    """``$XDG_STATE_HOME/undenia`` or ``~/.local/state/undenia``."""
    base = env.get("XDG_STATE_HOME", "").strip()
    if base and Path(base).is_absolute():
        return Path(base) / "undenia"
    return Path.home() / ".local" / "state" / "undenia"


def default_log_file(env: Mapping[str, str]) -> Path:
    return default_state_dir(env) / "goose-hooks.log"
