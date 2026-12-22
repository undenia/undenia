# SPDX-License-Identifier: Apache-2.0
"""Installer, checker and command line."""

from __future__ import annotations

import json
import os
import shlex
import stat
import sys
from pathlib import Path

import pytest

from undenia_goose_hooks import HookConfig
from undenia_goose_hooks._cli import main
from undenia_goose_hooks._install import (
    InstallError,
    check_plugin,
    default_goose_config,
    default_plugin_dir,
    describe_versions,
    gateway_routed_extensions,
    goose_version,
    hook_command,
    hooks_document,
    install_plugin,
    split_args,
    uninstall_plugin,
)

GOOSE_CONFIG = """extensions:
  developer: {type: platform, name: developer, enabled: true, bundled: true}
  records:
    type: stdio
    name: records
    cmd: /usr/local/bin/undenia-gateway
    args: [mcp-stdio, --server, records, --gateway, "https://gw.example", --, node, s.js]
  plain:
    type: stdio
    name: plain
    cmd: node
    args: [s.js]
  docs:
    type: streamable_http
    name: docs
    uri: https://gw.example/mcp/docs
    headers: {Authorization: "Bearer ${UNDENIA_TOKEN}"}
  remote:
    type: streamable_http
    name: remote
    uri: https://remote.example/mcp
  other: [not, a, mapping]
"""


def fake_goose(tmp_path: Path, version: str) -> str:
    script = tmp_path / f"goose-{version}"
    script.write_text(f"#!/bin/sh\necho ' {version}'\n")
    script.chmod(0o755)
    return str(script)


def test_default_locations(tmp_path: Path) -> None:
    root = {"GOOSE_PATH_ROOT": str(tmp_path)}
    assert default_plugin_dir(root) == tmp_path / ".agents" / "plugins" / "undenia"
    assert default_plugin_dir({}, tmp_path) == tmp_path / ".agents" / "plugins" / "undenia"
    assert default_plugin_dir({"GOOSE_PATH_ROOT": "rel"}).parts[-3:] == (
        ".agents",
        "plugins",
        "undenia",
    )
    assert default_goose_config(root) == tmp_path / "config" / "config.yaml"
    assert default_goose_config({"XDG_CONFIG_HOME": str(tmp_path)}) == (
        tmp_path / "goose" / "config.yaml"
    )
    assert default_goose_config({}).parts[-3:] == (".config", "goose", "config.yaml")


def test_hooks_document() -> None:
    command = hook_command("/opt/py env/bin/python")
    assert shlex.split(command) == [
        "/opt/py env/bin/python",
        "-I",
        "-m",
        "undenia_goose_hooks",
        "hook",
    ]
    post = hooks_document(command, HookConfig())["hooks"]
    assert sorted(post) == ["PostToolUse", "PostToolUseFailure"]
    action = post["PostToolUse"][0]["hooks"][0]
    assert action == {"type": "command", "command": command, "timeout": 7}
    assert "matcher" not in post["PostToolUse"][0]
    both = hooks_document(command, HookConfig(mode="pre-and-post", timeout=0.5))["hooks"]
    assert list(both) == ["PreToolUse", "PostToolUse", "PostToolUseFailure"]
    assert both["PreToolUse"][0]["hooks"][0]["on_failure"] == "allow"
    assert both["PreToolUse"][0]["hooks"][0]["timeout"] == 4


def test_gateway_routed_extensions(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    assert gateway_routed_extensions(path) == []
    path.write_text(GOOSE_CONFIG)
    assert gateway_routed_extensions(path) == ["records", "docs"]
    assert gateway_routed_extensions(path, "https://gw.example/") == ["records", "docs"]
    assert gateway_routed_extensions(path, "https://other.example") == ["records"]
    path.write_text("[1, 2]")
    assert gateway_routed_extensions(path) == []
    path.write_text("extensions: [1]")
    assert gateway_routed_extensions(path) == []
    path.write_text("extensions: {a: [unclosed")
    with pytest.raises(InstallError, match="cannot read"):
        gateway_routed_extensions(path)


def test_install_check_uninstall(tmp_path: Path) -> None:
    plugin = tmp_path / "plugins" / "undenia"
    config = HookConfig(endpoint="https://gw.example", skip_extensions=("records",))
    result = install_plugin(plugin, config, python=sys.executable)
    assert {p.name for p in result.written} == {"plugin.json", "hooks.json", "undenia.json"}
    manifest = json.loads((plugin / "plugin.json").read_text())
    assert manifest["name"] == "undenia"
    if os.name == "posix":
        assert stat.S_IMODE((plugin / "undenia.json").stat().st_mode) == 0o600
    env = {"UNDENIA_TOKEN": "t", "GOOSE_PATH_ROOT": str(tmp_path)}
    assert check_plugin(plugin, env, goose_config=tmp_path / "none.yaml") == []
    # Reinstalling over our own plugin is fine.
    install_plugin(plugin, HookConfig(), python=sys.executable)
    assert uninstall_plugin(plugin) is True
    assert not plugin.exists()
    assert uninstall_plugin(plugin) is False


def test_refuses_foreign_directories(tmp_path: Path) -> None:
    plugin = tmp_path / "undenia"
    plugin.mkdir()
    (plugin / "notes.txt").write_text("mine")
    with pytest.raises(InstallError, match="not an Undenia plugin"):
        install_plugin(plugin, HookConfig())
    with pytest.raises(InstallError, match="not removed"):
        uninstall_plugin(plugin)
    result = install_plugin(plugin, HookConfig(), force=True)
    assert result.notes and (plugin / "notes.txt").exists()


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    plugin = tmp_path / "undenia"
    result = install_plugin(plugin, HookConfig(), dry_run=True)
    assert len(result.written) == 3 and not plugin.exists()
    install_plugin(plugin, HookConfig())
    assert uninstall_plugin(plugin, dry_run=True) and plugin.exists()


def test_check_finds_problems(tmp_path: Path) -> None:
    plugin = tmp_path / "undenia"
    env = {"GOOSE_PATH_ROOT": str(tmp_path)}
    assert "no Undenia plugin" in check_plugin(plugin, env)[0].message

    install_plugin(plugin, HookConfig(endpoint="https://gw.example"), python="/nonexistent/py")
    messages = [p.message for p in check_plugin(plugin, env, goose_config=tmp_path / "c.yaml")]
    assert any("interpreter" in m for m in messages)
    assert any("UNDENIA_TOKEN" in m for m in messages)

    install_plugin(plugin, HookConfig(token_file=str(tmp_path / "missing")))
    problems = check_plugin(plugin, env, goose_config=tmp_path / "c.yaml")
    assert any("token file" in p.message for p in problems)
    assert any(not p.fatal and "no endpoint" in p.message for p in problems)

    settings = tmp_path / ".config" / "goose" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"disabledPlugins": ["undenia"]}))
    goose_cfg = tmp_path / "c.yaml"
    goose_cfg.write_text(f"plugins:\n  {plugin}:\n    enabled: false\n")
    install_plugin(plugin, HookConfig())
    messages = [p.message for p in check_plugin(plugin, env, goose_config=goose_cfg)]
    assert any("disabledPlugins" in m for m in messages)
    assert any("disables the plugin" in m for m in messages)

    project = tmp_path / "proj"
    (project / ".config" / "goose").mkdir(parents=True)
    (project / ".config" / "goose" / "settings.local.json").write_text(
        json.dumps({"disabledPlugins": ["undenia"]})
    )
    messages = [p.message for p in check_plugin(plugin, {}, project=project)]
    assert any("settings.local.json" in m for m in messages)

    (plugin / "hooks" / "hooks.json").write_text("{}")
    assert "missing or invalid" in check_plugin(plugin, env)[0].message
    (plugin / "hooks" / "hooks.json").write_text('{"hooks": {}}')
    assert any("no PostToolUse" in p.message for p in check_plugin(plugin, env))
    install_plugin(plugin, HookConfig())
    (plugin / "undenia.json").write_text("{")
    assert any("undenia.json" in p.message for p in check_plugin(plugin, env))


def test_check_goose_versions(tmp_path: Path) -> None:
    plugin = tmp_path / "undenia"
    install_plugin(plugin, HookConfig(goose_version="1.64.0"))
    env = {"GOOSE_PATH_ROOT": str(tmp_path)}

    def messages(goose: str) -> list[tuple[str, bool]]:
        return [(p.message, p.fatal) for p in check_plugin(plugin, env, goose_bin=goose)]

    assert any("1.34.0 or newer" in m and f for m, f in messages(fake_goose(tmp_path, "1.30.0")))
    assert any(
        "run install again" in m and not f for m, f in messages(fake_goose(tmp_path, "1.65.0"))
    )
    assert not any("Goose" in m for m, _ in messages(fake_goose(tmp_path, "1.64.0")))
    assert any("cannot run" in m for m, _ in messages(str(tmp_path / "no-goose")))


def test_goose_version_and_notes(tmp_path: Path) -> None:
    assert goose_version(fake_goose(tmp_path, "1.48.0")) == "1.48.0"
    assert goose_version(str(tmp_path / "missing")) is None
    bad = tmp_path / "bad"
    bad.write_text("#!/bin/sh\necho none\n")
    bad.chmod(0o755)
    assert goose_version(str(bad)) is None
    assert "unknown" in describe_versions(None)[0]
    assert "no plugin hooks" in describe_versions("1.30.0")[0]
    assert len(describe_versions("1.40.0")) == 2
    assert len(describe_versions("1.50.0")) == 1
    assert describe_versions("1.64.0") == []
    assert describe_versions("junk")[0].startswith("Goose version unknown")
    assert split_args(["a,b", " c ", ","]) == ["a", "b", "c"]


def test_cli_install_check_uninstall(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOOSE_PATH_ROOT", str(tmp_path))
    monkeypatch.setenv("UNDENIA_TOKEN", "t")
    monkeypatch.delenv("UNDENIA_ENDPOINT", raising=False)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(GOOSE_CONFIG)
    goose = fake_goose(tmp_path, "1.40.0")
    code = main(
        [
            "install",
            "--endpoint",
            "https://gw.example",
            "--goose",
            goose,
            "--skip-extension",
            "todo,apps",
            "--mode",
            "pre-and-post",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "not declared (already recorded by undenia-gateway): records, docs" in out
    assert "derived" in out and "result_missing" in out
    plugin = tmp_path / ".agents" / "plugins" / "undenia"
    config = json.loads((plugin / "undenia.json").read_text())
    assert config["skip_extensions"] == ["todo", "apps", "records", "docs"]
    assert config["goose_version"] == "1.40.0"
    assert config["mode"] == "pre-and-post"
    assert "t" not in config.values()

    assert main(["check", "--goose", goose]) == 0
    assert "declared to Undenia" in capsys.readouterr().out
    assert main(["uninstall"]) == 0
    assert "removed" in capsys.readouterr().out
    assert main(["uninstall"]) == 0
    assert "nothing to remove" in capsys.readouterr().out
    assert main(["check", "--goose", goose]) == 1


def test_cli_options_and_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOOSE_PATH_ROOT", str(tmp_path))
    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.delenv("UNDENIA_ENDPOINT", raising=False)
    token = tmp_path / "token"
    token.write_text("tok")
    token.chmod(0o600)
    plugin = tmp_path / "custom"
    code = main(
        [
            "install",
            "--plugin-dir",
            str(plugin),
            "--goose-version",
            "1.64.0",
            "--record-routed",
            "--token-file",
            str(token),
            "--dry-run",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0 and "would write" in out and "no --endpoint" in out
    assert not plugin.exists()
    assert main(["install", "--project", str(tmp_path / "p"), "--timeout", "50"]) == 2
    assert "timeout" in capsys.readouterr().err
    assert main(["install", "--project", str(tmp_path / "p")]) == 0
    assert (tmp_path / "p" / ".agents" / "plugins" / "undenia" / "plugin.json").exists()
    assert main(["check", "--project", str(tmp_path / "p")]) == 0
    assert main(["uninstall", "--project", str(tmp_path / "p"), "--dry-run"]) == 0
    assert "would remove" in capsys.readouterr().out


def test_cli_hook_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[list[str]] = []

    def fake(argv: list[str]) -> int:
        called.append(argv)
        return 0

    monkeypatch.setattr("undenia_goose_hooks._cli.hook_main", fake)
    assert main(["hook"]) == 0
    assert called == [[]]


def test_module_entry(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from undenia_goose_hooks import __main__ as entry

    monkeypatch.setattr("undenia_goose_hooks._hook.main", lambda argv: 0)
    monkeypatch.setattr(sys, "argv", ["x", "hook"])
    assert entry._run() == 0
    monkeypatch.setattr(sys, "argv", ["x", "--version"])
    with pytest.raises(SystemExit):
        entry._run()
    assert "undenia-goose-hooks" in capsys.readouterr().out
