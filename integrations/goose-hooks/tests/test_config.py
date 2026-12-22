# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from undenia_goose_hooks import HookConfig, load_config, parse_config
from undenia_goose_hooks._config import (
    ConfigError,
    default_log_file,
    read_token_file,
    resolve_token,
)


def test_defaults_when_the_file_is_absent(tmp_path: Path) -> None:
    assert load_config(tmp_path) == HookConfig()


def test_round_trip(tmp_path: Path) -> None:
    config = HookConfig(
        endpoint="https://gw.example:8443",
        agent_id="goose-alice",
        mode="pre-and-post",
        skip_extensions=("records", "docs"),
        goose_version="1.64.0",
        timeout=1.5,
        token_file="/etc/undenia/token",
        log_file="/tmp/x.log",
    )
    (tmp_path / "undenia.json").write_text(json.dumps(config.to_json()))
    assert load_config(tmp_path) == config
    assert config.to_json()["v"] == 1
    assert "endpoint" not in HookConfig().to_json()


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ([], "JSON object"),
        ({"v": 2}, "version"),
        ({"mode": "always"}, "mode"),
        ({"skip_extensions": "records"}, "skip_extensions"),
        ({"skip_extensions": [""]}, "skip_extensions"),
        ({"timeout": 0}, "timeout"),
        ({"timeout": 99}, "timeout"),
        ({"timeout": True}, "timeout"),
        ({"timeout": "2"}, "timeout"),
        ({"endpoint": "http://gw"}, "endpoint"),
        ({"endpoint": ""}, "endpoint"),
        ({"agent_id": 3}, "agent_id"),
    ],
)
def test_invalid_configurations(data: Any, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_config(data)


def test_unreadable_or_invalid_files(tmp_path: Path) -> None:
    path = tmp_path / "undenia.json"
    path.write_text("{nope")
    with pytest.raises(ConfigError, match="not valid JSON"):
        load_config(tmp_path)
    path.write_bytes(b" " * (64 * 1024 + 1))
    with pytest.raises(ConfigError, match="larger"):
        load_config(tmp_path)
    path.unlink()
    path.mkdir()
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path)


def test_duplicate_skips_are_removed() -> None:
    assert parse_config({"skip_extensions": ["a", "b", "a"]}).skip_extensions == ("a", "b")


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_token_file(tmp_path: Path) -> None:
    file = tmp_path / "token"
    file.write_text("  tok-123\n")
    file.chmod(0o644)
    with pytest.raises(ConfigError, match="owner only"):
        read_token_file(str(file))
    file.chmod(0o600)
    assert read_token_file(str(file)) == "tok-123"
    file.write_text("\n")
    with pytest.raises(ConfigError, match="empty"):
        read_token_file(str(file))
    file.write_bytes(b"x" * (16 * 1024 + 1))
    with pytest.raises(ConfigError, match="too large"):
        read_token_file(str(file))


def test_resolve_token(tmp_path: Path) -> None:
    file = tmp_path / "token"
    file.write_text("from-file")
    file.chmod(0o600)
    config = HookConfig(token_file=str(file))
    assert resolve_token(config, {"UNDENIA_TOKEN": "from-env"}) == "from-env"
    assert resolve_token(config, {"UNDENIA_TOKEN": " "}) == "from-file"
    assert resolve_token(HookConfig(), {}) is None


def test_default_log_file(tmp_path: Path) -> None:
    assert default_log_file({"XDG_STATE_HOME": str(tmp_path)}) == (
        tmp_path / "undenia" / "goose-hooks.log"
    )
    assert default_log_file({"XDG_STATE_HOME": "relative"}).parts[-3:] == (
        "state",
        "undenia",
        "goose-hooks.log",
    )
