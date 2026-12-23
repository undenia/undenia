# SPDX-License-Identifier: Apache-2.0
"""setup_codex.py: install, check, restore."""

from __future__ import annotations

import argparse
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
import tomlkit

import setup_codex as sc
from tests.conftest import fake_mcp_config

GW = "http://127.0.0.1:8787"

USER_CONFIG = """# my settings, kept by the setup
model = "gpt-5-codex"
approval_policy = "on-request"

[mcp_servers.files]
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem@2.5.0", "/srv/project"]
env_vars = ["HOME_HINT"]
env = { LOG_LEVEL = "warn" }  # inline env is kept
startup_timeout_sec = 20

[mcp_servers.github]
url = "https://mcp.example.com/mcp"
bearer_token_env_var = "GITHUB_PAT"
http_headers = { Authorization = "Bearer x", "X-Team" = "blue" }
env_http_headers = { "X-Api-Key" = "GH_KEY" }

[mcp_servers.legacy]
url = "https://old.example.com/mcp"
enabled = false
"""


def args_for(home: Path, **kw: Any) -> argparse.Namespace:
    base: dict[str, Any] = {
        "codex_home": home,
        "gateway": GW,
        "upstream": "openai",
        "model": None,
        "http": [],
        "skip": [],
        "gateway_bin": "undenia-gateway",
        "rotated_path": None,
        "otel": False,
        "dry_run": False,
    }
    base.update(kw)
    return argparse.Namespace(**base)


def install(home: Path, **kw: Any) -> int:
    return sc.cmd_install(args_for(home, **kw), fake_mcp_config())


def read(home: Path) -> dict[str, Any]:
    doc: dict[str, Any] = tomlkit.parse((home / "config.toml").read_text()).unwrap()
    return doc


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / ".codex"
    h.mkdir()
    (h / "config.toml").write_text(USER_CONFIG)
    return h


def test_install_declares_provider_and_keeps_user_settings(home: Path) -> None:
    assert install(home, http=["github"]) == 0
    text = (home / "config.toml").read_text()
    assert "# my settings, kept by the setup" in text
    assert "# inline env is kept" in text
    doc = read(home)
    assert doc["model_provider"] == "undenia"
    assert doc["model"] == "gpt-5-codex"
    assert doc["approval_policy"] == "on-request"
    assert doc["model_providers"]["undenia"] == {
        "name": "Undenia gateway",
        "base_url": f"{GW}/openai/v1",
        "env_key": "UNDENIA_TOKEN",
        "wire_api": "responses",
    }
    assert doc["otel"]["metrics_exporter"] == "none"
    assert doc["shell_environment_policy"]["exclude"] == ["UNDENIA_*"]


def test_install_wraps_stdio_with_mcp_config(home: Path) -> None:
    calls: list[list[str]] = []
    rc = sc.cmd_install(args_for(home), fake_mcp_config(calls))
    assert rc == 0
    files = read(home)["mcp_servers"]["files"]
    assert files["command"] == "undenia-gateway"
    assert files["args"] == [
        "mcp-stdio",
        "--server",
        "files",
        "--gateway",
        GW,
        "--",
        "npx",
        "-y",
        "@modelcontextprotocol/server-filesystem@2.5.0",
        "/srv/project",
    ]
    assert files["env_vars"] == ["HOME_HINT", "UNDENIA_GATEWAY_TOKEN"]
    assert files["env"] == {"LOG_LEVEL": "warn"}
    assert files["startup_timeout_sec"] == 20
    assert calls[0][:2] == ["--server", "files"]
    assert "--" in calls[0]


def test_install_proxies_http_and_removes_upstream_credentials(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, http=["github=gh"]) == 0
    gh = read(home)["mcp_servers"]["github"]
    assert gh["url"] == f"{GW}/mcp/gh"
    assert gh["bearer_token_env_var"] == "UNDENIA_GATEWAY_TOKEN"  # noqa: S105
    assert gh["http_headers"] == {"X-Team": "blue"}
    assert "env_http_headers" not in gh
    out = capsys.readouterr().out
    assert "removed bearer_token_env_var" in out
    assert "http_headers.authorization" in out
    assert "env_http_headers.x-api-key" in out
    assert "declare it in the gateway configuration" in out
    assert "NOT routed through the gateway: " not in out


def test_install_reports_unrouted_http(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert install(home) == 0
    out = capsys.readouterr().out
    assert "NOT routed through the gateway: github" in out
    assert "legacy" not in out.split("NOT routed")[1].splitlines()[0]
    assert sc.check_config(read(home), GW) == [
        "MCP server 'github' (HTTP) does not go to the gateway"
    ]


def test_install_with_token_file_uses_helpers(home: Path) -> None:
    tok = str(home.parent / "tok")
    assert install(home, http=["github"], rotated_path=tok) == 0
    doc = read(home)
    assert "--token-file" in doc["mcp_servers"]["files"]["args"]
    assert "env_vars" in doc["mcp_servers"]["files"]  # the user's own HOME_HINT stays
    assert doc["mcp_servers"]["files"]["env_vars"] == ["HOME_HINT"]
    assert doc["mcp_servers"]["github"]["http_headers_helper"].endswith(f"--token-file {tok}")


def test_install_is_idempotent(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert install(home, http=["github"]) == 0
    first = (home / "config.toml").read_text()
    capsys.readouterr()
    assert install(home, http=["github"]) == 0
    assert (home / "config.toml").read_text() == first
    out = capsys.readouterr().out
    assert "unchanged" in out
    assert "already routed through the gateway: files, github" in out


def test_install_skip_leaves_server(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert install(home, skip=["files"], http=["github"]) == 0
    assert read(home)["mcp_servers"]["files"]["command"] == "npx"
    assert "NOT routed through the gateway: files" in capsys.readouterr().out


def test_install_without_config(tmp_path: Path) -> None:
    home = tmp_path / "new"
    assert install(home, model="gpt-x") == 0
    doc = read(home)
    assert doc["model"] == "gpt-x"
    assert stat.S_IMODE((home / "config.toml").stat().st_mode) == 0o600
    assert not (home / "config.toml.undenia-backup").exists()
    assert sc.check_config(doc, GW) == []


def test_install_keeps_file_mode_and_backup(home: Path) -> None:
    os.chmod(home / "config.toml", 0o700)
    assert install(home, http=["github"]) == 0
    assert stat.S_IMODE((home / "config.toml").stat().st_mode) == 0o700
    assert (home / "config.toml.undenia-backup").read_text() == USER_CONFIG


def test_dry_run_writes_nothing(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert install(home, dry_run=True) == 0
    assert (home / "config.toml").read_text() == USER_CONFIG
    assert 'model_provider = "undenia"' in capsys.readouterr().out


def test_restore(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    install(home)
    assert sc.main(["--codex-home", str(home), "restore"]) == 0
    assert (home / "config.toml").read_text() == USER_CONFIG
    assert sc.main(["--codex-home", str(home), "restore"]) == 2
    assert "no backup" in capsys.readouterr().err


def test_otel_needs_token_file(home: Path) -> None:
    with pytest.raises(sc.SetupError, match="--otel needs --token-file"):
        install(home, otel=True)
    assert (home / "config.toml").read_text() == USER_CONFIG


def test_otel_traces_to_receiver(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (home / "config.toml").write_text(
        USER_CONFIG + '\n[otel]\nlog_user_prompt = true\nexporter = "statsig"\n'
    )
    tok = "/home/a b/tok"
    assert install(home, http=["github"], rotated_path=tok, otel=True) == 0
    otel = read(home)["otel"]
    assert otel["trace_exporter"] == {
        "otlp-http": {"endpoint": f"{GW}/v1/otlp/traces", "protocol": "binary"}
    }
    assert otel["exporter"] == {
        "otlp-http": {"endpoint": f"{GW}/v1/otlp/logs", "protocol": "binary"}
    }
    assert otel["headers_helper"] == "undenia-gateway mcp-headers --token-file '/home/a b/tok'"
    assert otel["log_user_prompt"] is False
    out = capsys.readouterr().out
    assert "log_user_prompt: set to false" in out
    assert "otel.exporter (logs): replaced by the gateway's receiver (it was 'statsig')" in out
    assert sc.check_config(read(home), GW, otel=True) == []
    # Idempotent: a second run keeps the gateway's log exporter without a note.
    assert install(home, http=["github"], rotated_path=tok, otel=True) == 0
    assert "replaced" not in capsys.readouterr().out


def test_log_exporter_elsewhere_is_reported(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    collector = '{ otlp-http = { endpoint = "https://collector/v1/logs" } }'
    (home / "config.toml").write_text(USER_CONFIG + f"\n[otel]\nexporter = {collector}\n")
    assert install(home, http=["github"]) == 0
    assert "Codex log events carry tool arguments and outputs in clear" in (capsys.readouterr().out)
    problems = sc.check_config(read(home), GW, otel=True)
    assert "otel.exporter does not send log events to the gateway's receiver" in problems
    assert install(home, http=["github"], rotated_path="/tok", otel=True) == 0
    assert "(it was 'https://collector/v1/logs')" in capsys.readouterr().out
    assert sc.check_config(read(home), GW, otel=True) == []


def test_profiles_are_reported(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (home / "config.toml").write_text(
        USER_CONFIG + '\n[profiles.local]\nmodel_provider = "ollama"\n'
        '[profiles.ok]\nmodel_provider = "undenia"\n[profiles.plain]\nmodel = "m"\n'
    )
    assert install(home, http=["github"]) == 0
    assert "profile local: selects model_provider 'ollama'" in capsys.readouterr().out
    assert sc.check_config(read(home), GW) == [
        "profile local selects model_provider 'ollama', not 'undenia'"
    ]


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ('mcp_servers = "x"', "'mcp_servers' must be a table"),
        ("mcp_servers = { a = 1 }", "mcp_servers.a must be a table"),
        ('model_providers = "x"', "'model_providers' must be a table"),
        ("[mcp_servers.a]\ncommand = 'x'\nenv = { UNDENIA_GATEWAY_TOKEN = 'v' }", "inline"),
        ("not = valid = toml", "is not valid TOML"),
    ],
)
def test_refuses_bad_config(home: Path, config: str, message: str) -> None:
    (home / "config.toml").write_text(config)
    with pytest.raises(sc.SetupError, match=message):
        install(home)
    assert (home / "config.toml").read_text() == config


def test_unknown_http_server(home: Path) -> None:
    with pytest.raises(sc.SetupError, match="unknown MCP servers: nope"):
        install(home, http=["nope"])


def test_server_without_transport_is_reported(home: Path) -> None:
    (home / "config.toml").write_text("[mcp_servers.odd]\nfoo = 1\n")
    assert install(home) == 0
    assert sc.check_config(read(home), GW) == ["MCP server 'odd' has neither command nor url"]


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("ftp://x", "must start with http"),
        ("http://user:pw@host", "credentials"),
        ("http://host/?a=1", "query string"),
    ],
)
def test_normalize_gateway_refuses(url: str, message: str) -> None:
    with pytest.raises(sc.SetupError, match=message):
        sc.normalize_gateway(url)


def test_normalize_and_names() -> None:
    assert sc.normalize_gateway(" https://gw.example.com/ ") == "https://gw.example.com"
    assert sc.server_name("My Server!") == "my-server"
    with pytest.raises(sc.SetupError):
        sc.server_name("!!")
    assert sc.parse_http(["a", "b=Other"]) == {"a": "a", "b": "other"}
    with pytest.raises(sc.SetupError):
        sc.parse_http(["=x"])


def test_default_codex_home(tmp_path: Path) -> None:
    assert sc.default_codex_home({"CODEX_HOME": str(tmp_path)}) == tmp_path
    assert sc.default_codex_home({}) == Path.home() / ".codex"


def test_parse_snippet_errors() -> None:
    with pytest.raises(sc.SetupError, match="invalid TOML"):
        sc.parse_snippet("[[", "a")
    with pytest.raises(sc.SetupError, match="no entry"):
        sc.parse_snippet("[mcp_servers.b]\nurl = 'x'\n", "a")


def fake_gateway(tmp_path: Path, script: str) -> str:
    exe = tmp_path / "fake-gateway"
    exe.write_text(f"#!{sys.executable}\nimport sys\n{script}\n")
    exe.chmod(0o755)
    return str(exe)


def test_run_mcp_config_calls_the_binary(tmp_path: Path) -> None:
    exe = fake_gateway(
        tmp_path,
        "assert sys.argv[1:4] == ['mcp-config', '--client', 'codex']\n"
        "print('[mcp_servers.a]')\nprint('url = \"u\"')",
    )
    assert "url" in sc.run_mcp_config(exe)(["--server", "a"])


def test_run_mcp_config_failures(tmp_path: Path) -> None:
    with pytest.raises(sc.SetupError, match="cannot run"):
        sc.run_mcp_config(str(tmp_path / "missing"))(["--server", "a"])
    exe = fake_gateway(tmp_path, "sys.stderr.write('bad server name')\nsys.exit(1)")
    with pytest.raises(sc.SetupError, match="bad server name"):
        sc.run_mcp_config(exe)(["--server", "a"])


def test_main_install_with_real_binary_option(home: Path, tmp_path: Path) -> None:
    exe = fake_gateway(tmp_path, "sys.exit(3)")
    rc = sc.main(["--codex-home", str(home), "install", "--gateway-bin", exe])
    assert rc == 2
    assert (home / "config.toml").read_text() == USER_CONFIG


def test_atomic_write_failure_keeps_original(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        sc.atomic_write(home / "config.toml", "x")
    assert (home / "config.toml").read_text() == USER_CONFIG
    assert [p.name for p in home.iterdir() if p.name.startswith(".config")] == []


def run_check(home: Path, *extra: str) -> int:
    return sc.main(["--codex-home", str(home), "check", "--gateway", GW, *extra])


def test_check_cli(
    home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("CODEX_API_KEY", raising=False)
    assert run_check(home) == 1
    out = capsys.readouterr().out
    assert "bypass: model_provider is 'openai'" in out
    assert "warning: shell_environment_policy" in out
    assert "warning: otel.metrics_exporter" in out
    install(home, http=["github"])
    capsys.readouterr()
    assert run_check(home) == 0
    assert "every model call and MCP server goes through undenia-gateway" in (
        capsys.readouterr().out
    )
    assert run_check(home, "--otel") == 1
    out = capsys.readouterr().out
    assert "trace_exporter does not send traces" in out
    assert "otel.exporter does not send log events" in out
    assert "headers_helper does not read" in out
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    assert run_check(home) == 0
    assert "warning: OPENAI_API_KEY is set" in capsys.readouterr().out


def test_check_provider_problems() -> None:
    doc: dict[str, Any] = {
        "model_provider": "undenia",
        "model_providers": {
            "undenia": {
                "base_url": "https://elsewhere/openai/v1",
                "env_key": "OPENAI_API_KEY",
                "experimental_bearer_token": "x",
                "http_headers": {},
            }
        },
        "otel": {"log_user_prompt": True},
        "mcp_servers": {
            "a": {"command": "npx"},
            "b": {"url": "http://127.0.0.1:8787/mcp/b", "bearer_token_env_var": "T"},
            "c": {"command": "npx", "enabled": False},
        },
    }
    assert sc.check_config(doc, GW) == [
        "model_providers.undenia.base_url is not at http://127.0.0.1:8787",
        "model_providers.undenia.env_key is not UNDENIA_TOKEN",
        "model_providers.undenia.experimental_bearer_token holds a credential in clear",
        "model_providers.undenia.http_headers holds a credential in clear",
        "MCP server 'a' (stdio) is not wrapped by mcp-stdio",
        "otel.log_user_prompt is true: prompts are exported in clear",
    ]
    assert "[model_providers.undenia] is missing" in sc.check_config(
        {"model_provider": "undenia"}, None
    )


def test_check_without_gateway_url() -> None:
    proxied = {"url": "https://gw/mcp/x", "http_headers_helper": "undenia-gateway mcp-headers"}
    assert sc.is_proxied(proxied, None)
    assert not sc.is_proxied({"url": "https://gw/mcp/x"}, None)
    assert sc.is_wrapped({"command": "/usr/bin/undenia-gateway", "args": ["mcp-stdio"]})
    assert not sc.is_wrapped({"command": "undenia-gateway", "args": ["serve"]})
    doc = {"otel": {"trace_exporter": {"otlp-http": {"endpoint": "https://gw/v1/otlp/traces"}}}}
    problems = sc.check_config(doc, None, otel=True)
    assert "otel.trace_exporter does not send traces to the gateway's receiver" not in problems


def test_token_hidden() -> None:
    assert sc.token_hidden({"shell_environment_policy": {"exclude": ["UNDENIA_*"]}})
    assert not sc.token_hidden(
        {"shell_environment_policy": {"exclude": ["UNDENIA_*"], "include_only": ["UNDENIA_*"]}}
    )
    assert not sc.token_hidden({})
