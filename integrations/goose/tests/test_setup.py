# SPDX-License-Identifier: Apache-2.0
"""setup_goose.py: what it writes into Goose's configuration directory."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest
import yaml
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import setup_goose as sg

GW = "http://127.0.0.1:8787"

# Shapes of config.yaml as Goose 1.64 writes it (`goose configure`), with a
# platform extension, a stdio server and a Streamable HTTP server.
GOOSE_CONFIG = """\
active_provider: openai
providers:
  openai:
    enabled: true
    model: gpt-4o
    configured: true
GOOSE_MODE: smart_approve
extensions:
  developer:
    type: platform
    name: developer
    description: Write and edit files, and execute shell commands
    display_name: Developer
    enabled: true
    bundled: true
  filesystem:
    type: stdio
    name: filesystem
    description: Files
    enabled: true
    cmd: npx
    args: ["-y", "@modelcontextprotocol/server-filesystem", "/srv/work"]
    envs: {}
    env_keys: []
    timeout: 300
  github:
    type: streamable_http
    name: GitHub
    description: GitHub
    enabled: true
    uri: https://api.githubcopilot.com/mcp/
    headers:
      Authorization: Bearer upstream-credential-TEST
      X-Custom: kept
    envs: {}
    env_keys: []
    timeout: 300
  disabled-tool:
    type: stdio
    name: disabled-tool
    enabled: false
    cmd: some-server
    args: []
"""

# Older layout (Goose 1.30): flat provider keys, builtin developer.
OLD_CONFIG = """\
GOOSE_PROVIDER: openai
GOOSE_MODEL: gpt-4o
extensions:
  developer:
    type: builtin
    name: developer
    enabled: true
    bundled: true
    timeout: 300
"""


def write_config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(text)
    return path


def run(tmp_path: Path, *args: str) -> int:
    return sg.main(["--config-dir", str(tmp_path), *args])


def config(tmp_path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((tmp_path / "config.yaml").read_text())
    return data


def test_install_wraps_proxies_and_writes_the_provider(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_config(tmp_path, GOOSE_CONFIG)
    assert run(tmp_path, "install", "--gateway", GW + "/", "--http", "github") == 0
    out = capsys.readouterr().out
    ext = config(tmp_path)["extensions"]

    fs = ext["filesystem"]
    assert fs["cmd"] == "undenia-gateway"
    assert fs["args"] == [
        "mcp-stdio",
        "--server",
        "filesystem",
        "--gateway",
        GW,
        "--",
        "npx",
        "-y",
        "@modelcontextprotocol/server-filesystem",
        "/srv/work",
    ]
    assert fs["env_keys"] == ["UNDENIA_GATEWAY_TOKEN"]

    gh = ext["github"]
    assert gh["uri"] == f"{GW}/mcp/github"
    assert gh["headers"] == {"X-Custom": "kept", "Authorization": "Bearer ${UNDENIA_TOKEN}"}
    assert gh["env_keys"] == ["UNDENIA_TOKEN"]
    assert "removed the Authorization header" in out
    assert "mcp.servers: [{name: github" in out

    assert ext["disabled-tool"]["cmd"] == "undenia-gateway"  # disabled ones too
    assert ext["developer"]["enabled"] is True
    assert "run inside Goose, NOT recorded by the gateway: " in out
    assert "developer" in out

    provider = json.loads((tmp_path / "custom_providers" / "undenia.json").read_text())
    assert provider == sg.provider_config(GW, "openai", ["gpt-4o-mini"])
    assert provider["api_key_env"] == "UNDENIA_TOKEN"
    assert provider["base_url"] == f"{GW}/openai/v1/chat/completions"
    mode = stat.S_IMODE((tmp_path / "custom_providers" / "undenia.json").stat().st_mode)
    assert mode == 0o600

    backup = tmp_path / ("config.yaml" + sg.BACKUP_SUFFIX)
    assert backup.read_text() == GOOSE_CONFIG
    assert config(tmp_path)["active_provider"] == "openai"  # no --set-default


def test_disabled_stdio_extension_is_wrapped_too(tmp_path: Path) -> None:
    """So that enabling it later does not open a bypass."""
    write_config(tmp_path, GOOSE_CONFIG)
    run(tmp_path, "install")
    # disabled-tool has cmd some-server: wrapped like the others.
    assert config(tmp_path)["extensions"]["disabled-tool"]["cmd"] == "undenia-gateway"


def test_install_is_idempotent(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(tmp_path, GOOSE_CONFIG)
    run(tmp_path, "install", "--http", "github", "--strict", "--set-default")
    first = (tmp_path / "config.yaml").read_text()
    capsys.readouterr()
    run(tmp_path, "install", "--http", "github", "--strict", "--set-default")
    out = capsys.readouterr().out
    assert (tmp_path / "config.yaml").read_text() == first
    assert "unchanged" in out
    assert "already routed through the gateway: disabled-tool, filesystem, github" in out


def test_strict_disables_in_process_extensions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_config(tmp_path, GOOSE_CONFIG)
    run(tmp_path, "install", "--strict", "--http", "github")
    ext = config(tmp_path)["extensions"]
    assert ext["developer"]["enabled"] is False
    for name in sg.KNOWN_IN_PROCESS:
        assert ext[name]["enabled"] is False, name
        assert ext[name]["type"] in {"platform", "builtin"}
    assert "disabled (run inside Goose)" in capsys.readouterr().out


def test_set_default_new_layout(tmp_path: Path) -> None:
    write_config(tmp_path, GOOSE_CONFIG)
    run(tmp_path, "install", "--model", "m1", "--model", "m2", "--set-default")
    cfg = config(tmp_path)
    assert cfg["active_provider"] == "undenia"
    assert cfg["providers"]["undenia"] == {"enabled": True, "model": "m1", "configured": True}
    assert cfg["providers"]["openai"]["model"] == "gpt-4o"
    assert cfg["GOOSE_PROVIDER"] == "undenia"
    assert cfg["GOOSE_MODEL"] == "m1"
    provider = json.loads((tmp_path / "custom_providers" / "undenia.json").read_text())
    assert [m["name"] for m in provider["models"]] == ["m1", "m2"]


def test_set_default_old_layout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(tmp_path, OLD_CONFIG)
    run(tmp_path, "install", "--set-default", "--strict")
    cfg = config(tmp_path)
    assert cfg["GOOSE_PROVIDER"] == "undenia"
    assert "active_provider" not in cfg
    assert cfg["extensions"]["developer"]["type"] == "builtin"
    assert cfg["extensions"]["developer"]["enabled"] is False


def test_install_without_config_creates_one(tmp_path: Path) -> None:
    assert run(tmp_path, "install", "--set-default", "--upstream", "litellm") == 0
    cfg = config(tmp_path)
    assert cfg["GOOSE_PROVIDER"] == "undenia"
    assert cfg["extensions"] == {}
    assert not (tmp_path / ("config.yaml" + sg.BACKUP_SUFFIX)).exists()
    provider = json.loads((tmp_path / "custom_providers" / "undenia.json").read_text())
    assert provider["base_url"] == f"{GW}/litellm/v1/chat/completions"


def test_empty_config_file(tmp_path: Path) -> None:
    write_config(tmp_path, "")
    assert run(tmp_path, "install") == 0


def test_dry_run_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(tmp_path, GOOSE_CONFIG)
    assert run(tmp_path, "install", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "# would write" in out
    assert "mcp-stdio" in out
    assert (tmp_path / "config.yaml").read_text() == GOOSE_CONFIG
    assert not (tmp_path / "custom_providers").exists()


def test_skip_leaves_a_stdio_extension(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(tmp_path, GOOSE_CONFIG)
    run(tmp_path, "install", "--skip", "filesystem", "--skip", "disabled-tool")
    assert config(tmp_path)["extensions"]["filesystem"]["cmd"] == "npx"
    out = capsys.readouterr().out
    assert "NOT routed through the gateway: filesystem, github" in out


def test_http_with_explicit_server_name(tmp_path: Path) -> None:
    write_config(tmp_path, GOOSE_CONFIG)
    run(tmp_path, "install", "--http", "github=GitHub Copilot")
    assert config(tmp_path)["extensions"]["github"]["uri"] == f"{GW}/mcp/github-copilot"


def test_other_extension_types_are_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_config(tmp_path, "extensions:\n  old:\n    type: sse\n    uri: http://x/sse\n")
    run(tmp_path, "install")
    assert "NOT routed through the gateway: old" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("text", "args", "message"),
    [
        (GOOSE_CONFIG, ["--gateway", "ftp://x"], "must start with http"),
        (GOOSE_CONFIG, ["--gateway", "https://user:pw@gw"], "credentials"),
        (GOOSE_CONFIG, ["--gateway", "https://gw/?k=v"], "query string"),
        (GOOSE_CONFIG, ["--http", "nope"], "unknown extensions"),
        (GOOSE_CONFIG, ["--http", "=x"], "NAME or NAME=SERVER"),
        (GOOSE_CONFIG, ["--http", "github=***"], "server name"),
        ("- a\n- b\n", [], "not a YAML mapping"),
        ("extensions: [1]\n", [], "must be a mapping"),
        ("extensions:\n  x: 1\n", [], "must be a mapping"),
        ("extensions:\n  x: {type: stdio}\n", [], "has no cmd"),
        (
            "extensions:\n  x: {type: stdio, cmd: a, envs: {UNDENIA_GATEWAY_TOKEN: v}}\n",
            [],
            "inline",
        ),
        ("extensions: {a: [unclosed\n", [], "error"),
    ],
)
def test_refusals_leave_the_config_untouched(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    text: str,
    args: list[str],
    message: str,
) -> None:
    write_config(tmp_path, text)
    assert run(tmp_path, "install", *args) == 2
    assert message in capsys.readouterr().err
    assert (tmp_path / "config.yaml").read_text() == text
    assert not (tmp_path / "custom_providers").exists()


def test_a_failed_write_keeps_the_previous_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failure isolation: Goose's config is replaced atomically or not at all."""
    write_config(tmp_path, GOOSE_CONFIG)

    def boom(src: str, dst: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        sg.atomic_write(tmp_path / "config.yaml", "garbage")
    assert (tmp_path / "config.yaml").read_text() == GOOSE_CONFIG
    assert [p.name for p in tmp_path.iterdir()] == ["config.yaml"]


def test_atomic_write_keeps_the_file_mode(tmp_path: Path) -> None:
    path = write_config(tmp_path, "a: 1\n")
    path.chmod(0o640)
    sg.atomic_write(path, "a: 2\n")
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_check_reports_bypasses(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(tmp_path, GOOSE_CONFIG)
    assert run(tmp_path, "check") == 1
    out = capsys.readouterr().out
    assert "default provider is 'openai'" in out
    assert "undenia.json is missing" in out
    assert "'filesystem' (stdio) is not wrapped" in out
    assert "'github' (streamable_http) does not go to the gateway" in out
    assert "'developer' (platform) runs inside Goose" in out
    assert "'apps' (platform, on by default)" in out
    assert "disabled-tool" not in out


def test_check_passes_after_strict_install(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GOOSE_PROVIDER", raising=False)
    write_config(tmp_path, GOOSE_CONFIG)
    run(tmp_path, "install", "--http", "github", "--strict", "--set-default")
    capsys.readouterr()
    assert run(tmp_path, "check", "--gateway", GW) == 0
    assert "every model call and extension goes through" in capsys.readouterr().out
    # Without --gateway, the proxied extension is recognised by its header.
    assert run(tmp_path, "check") == 0
    # The environment overrides the configured provider, as in Goose.
    monkeypatch.setenv("GOOSE_PROVIDER", "openai")
    assert run(tmp_path, "check") == 1


def test_check_allow_hooks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GOOSE_PROVIDER", raising=False)
    monkeypatch.setenv("GOOSE_PATH_ROOT", str(tmp_path / "root"))
    write_config(tmp_path, GOOSE_CONFIG)
    run(tmp_path, "install", "--http", "github", "--set-default")
    capsys.readouterr()
    assert run(tmp_path, "check") == 1
    capsys.readouterr()
    # Asked for, but no plugin: still a bypass.
    assert run(tmp_path, "check", "--allow-hooks") == 1
    assert "no undenia-goose-hooks plugin" in capsys.readouterr().out
    plugin = tmp_path / "root" / ".agents" / "plugins" / "undenia"
    plugin.mkdir(parents=True)
    (plugin / "plugin.json").write_text('{"name": "undenia"}')
    assert run(tmp_path, "check", "--allow-hooks") == 1  # not ours: no marker
    capsys.readouterr()
    (plugin / "plugin.json").write_text('{"name": "undenia", "x-undenia": {"version": "0"}}')
    assert sg.hooks_plugin_dir() == plugin
    assert run(tmp_path, "check", "--allow-hooks") == 0
    out = capsys.readouterr().out
    assert "declared by the hooks plugin" in out
    other = tmp_path / "elsewhere"
    assert run(tmp_path, "check", "--allow-hooks", "--hooks-plugin-dir", str(other)) == 1
    monkeypatch.delenv("GOOSE_PATH_ROOT")
    assert sg.hooks_plugin_dir() == Path.home() / ".agents" / "plugins" / "undenia"


def test_check_flags_unknown_types(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(tmp_path, "extensions:\n  old: {type: sse, uri: http://x}\n")
    run(tmp_path, "check")
    assert "has type 'sse': not recorded" in capsys.readouterr().out


def test_check_of_the_example_config() -> None:
    """The example config.yaml shipped in config/ passes the check."""
    root = Path(__file__).parent.parent / "config"
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    assert sg.check_config(cfg, root, GW) == []
    provider = json.loads((root / "custom_providers" / "undenia.json").read_text())
    assert provider == sg.provider_config(GW, "openai", [cfg["GOOSE_MODEL"]])


def test_restore(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(tmp_path, GOOSE_CONFIG)
    run(tmp_path, "install")
    assert run(tmp_path, "restore") == 0
    assert (tmp_path / "config.yaml").read_text() == GOOSE_CONFIG
    assert run(tmp_path, "restore") == 2
    assert "no backup" in capsys.readouterr().err


def test_default_config_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert sg.default_config_dir({"GOOSE_PATH_ROOT": "/opt/g"}) == Path("/opt/g/config")
    assert sg.default_config_dir({"XDG_CONFIG_HOME": "/x"}) == Path("/x/goose")
    assert sg.default_config_dir({"GOOSE_PATH_ROOT": "rel"}) == Path.home() / ".config" / "goose"
    monkeypatch.setenv("GOOSE_PATH_ROOT", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert sg.default_config_dir() == tmp_path / "config"
    assert sg.main(["install"]) == 0
    assert (tmp_path / "config" / "custom_providers" / "undenia.json").exists()


def test_server_name() -> None:
    assert sg.server_name("GitHub Copilot") == "github-copilot"
    assert sg.server_name("my_server") == "my_server"
    with pytest.raises(sg.SetupError):
        sg.server_name("--")


def test_script_runs_as_a_program(tmp_path: Path) -> None:
    import subprocess
    import sys

    script = Path(sg.__file__)
    out = subprocess.run(
        [sys.executable, str(script), "--config-dir", str(tmp_path), "install", "--dry-run"],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": ""},
    )
    assert out.returncode == 0, out.stderr


# Property: whatever the extensions and the environment hold, install never
# writes the gateway token to a file, keeps no upstream credential in a
# proxied extension, and a second install changes nothing.
NAMES = st.from_regex(r"[a-z][a-z0-9_-]{0,12}", fullmatch=True)
ARGS = st.lists(st.text(st.characters(min_codepoint=0x20, max_codepoint=0x7E), max_size=20))
EXTENSION = st.one_of(
    st.fixed_dictionaries(
        {"type": st.just("stdio"), "cmd": NAMES, "args": ARGS, "enabled": st.booleans()}
    ),
    st.fixed_dictionaries(
        {
            "type": st.just("streamable_http"),
            "uri": st.just("https://mcp.example.com/mcp"),
            # Values behind a marker, so they cannot match generated text by chance
            # (Hypothesis readily tries "00000000"), and distinct, so a kept header
            # never carries the value of a removed credential header.
            "headers": st.dictionaries(
                st.sampled_from(["Authorization", "x-api-key", "X-Trace"]),
                st.text(st.characters(min_codepoint=0x21, max_codepoint=0x7E), min_size=8).map(
                    lambda v: f"hdr~{v}"
                ),
                max_size=3,
            ).filter(lambda h: len(set(h.values())) == len(h)),
            "enabled": st.booleans(),
        }
    ),
    st.fixed_dictionaries({"type": st.sampled_from(["builtin", "platform"])}),
)


@settings(
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    extensions=st.dictionaries(NAMES, EXTENSION, max_size=5),
    token=st.text(st.characters(min_codepoint=0x21, max_codepoint=0x7E), min_size=16).map(
        lambda v: f"tok~{v}"
    ),
    strict=st.booleans(),
)
def test_property_no_secret_written_and_idempotent(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    extensions: dict[str, dict[str, Any]],
    token: str,
    strict: bool,
) -> None:
    home = tmp_path_factory.mktemp("goose")
    monkeypatch.setenv("UNDENIA_TOKEN", token)
    monkeypatch.setenv("UNDENIA_GATEWAY_TOKEN", token)
    write_config(home, yaml.safe_dump({"extensions": extensions}))
    http = [k for k, v in extensions.items() if v["type"] == "streamable_http"]
    args = ["install", "--set-default", *(f"--http={k}" for k in http)]
    if strict:
        args.append("--strict")
    assert run(home, *args) == 0
    written = (home / "config.yaml").read_text() + (
        home / "custom_providers" / "undenia.json"
    ).read_text()
    assert token not in written
    cfg = config(home)
    for key in http:
        headers = cfg["extensions"][key]["headers"]
        assert headers["Authorization"] == "Bearer ${UNDENIA_TOKEN}"
        assert not {h.lower() for h in headers} & {"x-api-key", "api-key"}
        original = extensions[key].get("headers", {})
        for name, value in original.items():
            if name.lower() in {"authorization", "x-api-key"}:
                assert value not in yaml.safe_dump(cfg["extensions"][key])
    assert sg.check_config(cfg, home, GW) == [] or not strict
    before = (home / "config.yaml").read_text()
    assert run(home, *args) == 0
    assert (home / "config.yaml").read_text() == before
