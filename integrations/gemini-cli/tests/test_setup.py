# SPDX-License-Identifier: Apache-2.0
"""setup_gemini.py: install, check, restore."""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

import setup_gemini as sg
from tests.conftest import fake_mcp_config

GW = "http://127.0.0.1:8787"

USER_SETTINGS: dict[str, Any] = {
    "general": {"vimMode": True},
    "security": {"auth": {"selectedType": "oauth-personal"}},
    "telemetry": {"enabled": True, "target": "gcp"},
    "mcpServers": {
        "files": {
            "command": "npx",
            "args": ["-y", "@modelcontextprotocol/server-filesystem@2.5.0", "/srv/project"],
            "env": {"LOG_LEVEL": "warn"},
            "cwd": "/srv",
            "timeout": 20000,
            "includeTools": ["read_file"],
        },
        "github": {
            "httpUrl": "https://mcp.example.com/mcp",
            "headers": {"Authorization": "Bearer x", "X-Team": "blue", "X-Api-Key": "k"},
            "oauth": {"enabled": True},
            "authProviderType": "google_credentials",
        },
        "legacy": {"url": "https://old.example.com/sse", "type": "sse"},
    },
}


def args_for(settings: Path, **kw: Any) -> argparse.Namespace:
    base: dict[str, Any] = {
        "settings": settings,
        "gateway": GW,
        "upstream": "gemini",
        "model": None,
        "http": [],
        "skip": [],
        "gateway_bin": "undenia-gateway",
        "rotated_path": None,
        "otel": False,
        "otlp_endpoint": None,
        "dry_run": False,
    }
    base.update(kw)
    return argparse.Namespace(**base)


def install(settings: Path, **kw: Any) -> int:
    return sg.cmd_install(args_for(settings, **kw), fake_mcp_config())


def read(settings: Path) -> dict[str, Any]:
    doc: dict[str, Any] = json.loads(settings.read_text())
    return doc


@pytest.fixture
def settings(tmp_path: Path) -> Path:
    path = tmp_path / ".gemini" / "settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps(USER_SETTINGS, indent=2))
    return path


def test_install_selects_the_gateway_and_keeps_user_settings(
    settings: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(settings, http=["github"]) == 0
    doc = read(settings)
    assert doc["general"] == {"vimMode": True}
    assert doc["security"]["auth"] == {"selectedType": "gemini-api-key"}
    assert doc["security"]["environmentVariableRedaction"] == {
        "allowed": ["UNDENIA_GATEWAY_TOKEN"],
        "enabled": True,
    }
    assert doc["privacy"] == {"usageStatisticsEnabled": False}
    # Telemetry was on (to Google Cloud): prompts are no longer exported in clear.
    assert doc["telemetry"] == {"enabled": True, "target": "gcp", "logPrompts": False}
    out = capsys.readouterr().out
    assert "selectedType was 'oauth-personal'" in out
    assert "telemetry.logPrompts: set to false" in out
    assert f"export GOOGLE_GEMINI_BASE_URL={GW}/gemini" in out
    assert "export GEMINI_API_KEY=<gateway token>" in out


def test_install_wraps_stdio_with_mcp_config(settings: Path) -> None:
    calls: list[list[str]] = []
    assert sg.cmd_install(args_for(settings), fake_mcp_config(calls)) == 0
    files = read(settings)["mcpServers"]["files"]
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
    assert files["env"] == {"LOG_LEVEL": "warn", "UNDENIA_GATEWAY_TOKEN": "$UNDENIA_GATEWAY_TOKEN"}
    assert files["cwd"] == "/srv"
    assert files["timeout"] == 20000
    assert files["includeTools"] == ["read_file"]
    assert calls[0][:2] == ["--server", "files"]
    assert "--" in calls[0]


def test_install_proxies_http_and_removes_upstream_credentials(
    settings: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(settings, http=["github=gh", "legacy"]) == 0
    servers = read(settings)["mcpServers"]
    assert servers["github"] == {
        "httpUrl": f"{GW}/mcp/gh",
        "headers": {"X-Team": "blue", "Authorization": "Bearer $UNDENIA_GATEWAY_TOKEN"},
    }
    # An SSE server becomes a Streamable HTTP server at the gateway.
    assert servers["legacy"] == {
        "httpUrl": f"{GW}/mcp/legacy",
        "headers": {"Authorization": "Bearer $UNDENIA_GATEWAY_TOKEN"},
    }
    out = capsys.readouterr().out
    assert "removed oauth, authProviderType, headers.authorization, headers.x-api-key" in out
    assert "declare it in the gateway configuration" in out
    assert "NOT routed through the gateway" not in out
    assert "Bearer x" not in settings.read_text()


def test_install_reports_unrouted_remote_servers(
    settings: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(settings) == 0
    assert "NOT routed through the gateway: github, legacy" in capsys.readouterr().out
    assert sg.check_settings(read(settings), GW) == [
        "MCP server 'github' (remote) does not go to the gateway",
        "MCP server 'github' holds a credential in clear (headers)",
        "MCP server 'legacy' (remote) does not go to the gateway",
    ]


def test_install_with_token_file(settings: Path) -> None:
    tok = str(settings.parent / "tok")
    assert install(settings, http=["github"], rotated_path=tok) == 0
    files = read(settings)["mcpServers"]["files"]
    assert files["args"][5:7] == ["--token-file", tok]
    assert files["env"] == {"LOG_LEVEL": "warn"}
    # Remote servers still read the token from the environment (no headers helper).
    assert read(settings)["mcpServers"]["github"]["headers"]["Authorization"].startswith("Bearer $")


def test_install_is_idempotent(settings: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert install(settings, http=["github", "legacy"], otel=True) == 0
    first = settings.read_text()
    capsys.readouterr()
    assert install(settings, http=["github", "legacy"], otel=True) == 0
    assert settings.read_text() == first
    out = capsys.readouterr().out
    assert "unchanged" in out
    assert "already routed through the gateway: files, github, legacy" in out


def test_install_skip_leaves_server(settings: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert install(settings, skip=["files"], http=["github", "legacy"]) == 0
    assert read(settings)["mcpServers"]["files"]["command"] == "npx"
    assert "NOT routed through the gateway: files" in capsys.readouterr().out


def test_install_without_settings(tmp_path: Path) -> None:
    path = tmp_path / "new" / "settings.json"
    assert install(path, model="gemini-2.5-pro") == 0
    doc = read(path)
    assert doc["model"] == {"name": "gemini-2.5-pro"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not path.with_name("settings.json.undenia-backup").exists()
    assert sg.check_settings(doc, GW) == []
    assert "telemetry" not in doc


def test_install_keeps_file_mode_and_backup(settings: Path) -> None:
    original = settings.read_text()
    os.chmod(settings, 0o640)
    assert install(settings, http=["github", "legacy"]) == 0
    assert stat.S_IMODE(settings.stat().st_mode) == 0o640
    assert settings.with_name("settings.json.undenia-backup").read_text() == original


def test_install_reads_comments(settings: Path, capsys: pytest.CaptureFixture[str]) -> None:
    settings.write_text(
        '{\n  // my settings\n  "general": {"vimMode": true}, /* "http://x" */\n'
        '  "ui": {"theme": "a // b /* c */ \\" d"}\n}\n'
    )
    assert install(settings) == 0
    doc = read(settings)
    assert doc["ui"]["theme"] == 'a // b /* c */ " d'
    assert "comments are not kept" in capsys.readouterr().out


def test_dry_run_writes_nothing(settings: Path, capsys: pytest.CaptureFixture[str]) -> None:
    original = settings.read_text()
    assert install(settings, dry_run=True) == 0
    assert settings.read_text() == original
    assert '"selectedType": "gemini-api-key"' in capsys.readouterr().out


def test_restore(settings: Path, capsys: pytest.CaptureFixture[str]) -> None:
    original = settings.read_text()
    install(settings)
    assert sg.main(["--settings", str(settings), "restore"]) == 0
    assert settings.read_text() == original
    assert sg.main(["--settings", str(settings), "restore"]) == 2
    assert "no backup" in capsys.readouterr().err


def test_otel_to_the_grpc_receiver(settings: Path, capsys: pytest.CaptureFixture[str]) -> None:
    doc = dict(USER_SETTINGS)
    doc["telemetry"] = {"enabled": True, "outfile": "/tmp/t.log", "logPrompts": True}
    settings.write_text(json.dumps(doc))
    assert install(settings, http=["github", "legacy"], otel=True) == 0
    assert read(settings)["telemetry"] == {
        "enabled": True,
        "target": "local",
        "otlpEndpoint": "http://127.0.0.1:4317",
        "otlpProtocol": "grpc",
        "otlpHeaders": {"Authorization": "Bearer ${UNDENIA_GATEWAY_TOKEN}"},
        "traces": True,
        "logPrompts": False,
    }
    assert "otlp.grpc_listen" in capsys.readouterr().out
    assert sg.check_settings(read(settings), GW, otel=True) == []
    assert install(settings, otel=True, otlp_endpoint="https://otlp.example.com:443/") == 0
    assert read(settings)["telemetry"]["otlpEndpoint"] == "https://otlp.example.com:443"


def test_default_otlp() -> None:
    assert sg.default_otlp("https://gw.example.com/base") == "https://gw.example.com:4317"
    assert sg.default_otlp("http://[::1]:8787") == "http://[::1]:4317"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('{"mcpServers": "x"}', "'mcpServers' must be an object"),
        ('{"mcpServers": {"a": 1}}', "mcpServers.a must be an object"),
        ('{"security": "x"}', "'security' must be an object"),
        ('{"mcpServers": {"a": {"command": "x", "env": []}}}', "env must be an object"),
        (
            '{"mcpServers": {"a": {"command": "x", "env": {"UNDENIA_GATEWAY_TOKEN": "v"}}}}',
            "inline",
        ),
        ("{not json", "is not valid JSON"),
        ("[1]", "must be a JSON object"),
        ("{} /* open", "unterminated"),
    ],
)
def test_refuses_bad_settings(settings: Path, text: str, message: str) -> None:
    settings.write_text(text)
    with pytest.raises(sg.SetupError, match=message):
        install(settings)
    assert settings.read_text() == text


def test_empty_settings_file(settings: Path) -> None:
    settings.write_text("  \n")
    assert install(settings) == 0
    assert read(settings)["security"]["auth"]["selectedType"] == "gemini-api-key"


def test_unknown_http_server(settings: Path) -> None:
    with pytest.raises(sg.SetupError, match="unknown MCP servers: nope"):
        install(settings, http=["nope"])


def test_server_without_transport_is_reported(settings: Path) -> None:
    settings.write_text('{"mcpServers": {"odd": {"tcp": "localhost:9"}}}')
    assert install(settings) == 0
    assert sg.check_settings(read(settings), GW) == [
        "MCP server 'odd' has neither command nor httpUrl"
    ]


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("ftp://x", "must start with http"),
        ("http://user:pw@host", "credentials"),
        ("http://host/?a=1", "query string"),
    ],
)
def test_normalize_gateway_refuses(url: str, message: str) -> None:
    with pytest.raises(sg.SetupError, match=message):
        sg.normalize_gateway(url)


def test_normalize_and_names() -> None:
    assert sg.normalize_gateway(" https://gw.example.com/ ") == "https://gw.example.com"
    assert sg.server_name("My Server!") == "my-server"
    with pytest.raises(sg.SetupError):
        sg.server_name("!!")
    assert sg.parse_http(["a", "b=Other"]) == {"a": "a", "b": "other"}
    with pytest.raises(sg.SetupError):
        sg.parse_http(["=x"])


def test_settings_paths() -> None:
    assert sg.default_settings_path() == Path.home() / ".gemini" / "settings.json"
    assert sg.system_settings_path({}) == Path("/etc/gemini-cli/settings.json")
    assert sg.system_settings_path({"GEMINI_CLI_SYSTEM_SETTINGS_PATH": "/x/s.json"}) == Path(
        "/x/s.json"
    )


def test_parse_snippet_errors() -> None:
    with pytest.raises(sg.SetupError, match="invalid JSON"):
        sg.parse_snippet("# comment\n{", "a")
    with pytest.raises(sg.SetupError, match="no entry"):
        sg.parse_snippet('{"mcpServers": {"b": {}}}', "a")


def fake_gateway(tmp_path: Path, script: str) -> str:
    exe = tmp_path / "fake-gateway"
    exe.write_text(f"#!{sys.executable}\nimport sys\n{script}\n")
    exe.chmod(0o755)
    return str(exe)


def test_run_mcp_config_calls_the_binary(tmp_path: Path) -> None:
    exe = fake_gateway(
        tmp_path,
        "assert sys.argv[1:4] == ['mcp-config', '--client', 'gemini']\n"
        'print(\'# json\')\nprint(\'{"mcpServers": {"a": {"httpUrl": "u"}}}\')',
    )
    assert "httpUrl" in sg.run_mcp_config(exe)(["--server", "a"])


def test_run_mcp_config_failures(tmp_path: Path) -> None:
    with pytest.raises(sg.SetupError, match="cannot run"):
        sg.run_mcp_config(str(tmp_path / "missing"))(["--server", "a"])
    exe = fake_gateway(tmp_path, "sys.stderr.write('bad server name')\nsys.exit(1)")
    with pytest.raises(sg.SetupError, match="bad server name"):
        sg.run_mcp_config(exe)(["--server", "a"])


def test_main_install_with_a_failing_binary(settings: Path, tmp_path: Path) -> None:
    original = settings.read_text()
    exe = fake_gateway(tmp_path, "sys.exit(3)")
    assert sg.main(["--settings", str(settings), "install", "--gateway-bin", exe]) == 2
    assert settings.read_text() == original


def test_main_default_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert sg.main(["restore"]) == 2


def test_atomic_write_failure_keeps_original(
    settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = settings.read_text()

    def boom(*_: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        sg.atomic_write(settings, "x")
    assert settings.read_text() == original
    assert [p.name for p in settings.parent.iterdir() if p.name.startswith(".settings")] == []


def gateway_env(monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
    for key in (sg.BASE_URL_ENV, sg.MODEL_TOKEN_ENV, *sg.PROVIDER_ENV):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)


def run_check(settings: Path, *extra: str) -> int:
    return sg.main(["--settings", str(settings), "check", "--gateway", GW, *extra])


def test_check_cli(
    settings: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_CLI_SYSTEM_SETTINGS_PATH", str(tmp_path / "none.json"))
    gateway_env(monkeypatch)
    assert run_check(settings) == 1
    out = capsys.readouterr().out
    assert "bypass: security.auth.selectedType is 'oauth-personal'" in out
    assert "bypass: GOOGLE_GEMINI_BASE_URL is not set" in out
    assert "bypass: GEMINI_API_KEY is not set" in out
    assert "warning: security.environmentVariableRedaction.enabled" in out
    assert "warning: privacy.usageStatisticsEnabled" in out
    install(settings, http=["github", "legacy"])
    capsys.readouterr()
    gateway_env(monkeypatch, GOOGLE_GEMINI_BASE_URL=f"{GW}/gemini", GEMINI_API_KEY="tok")
    assert run_check(settings) == 0
    assert "every model call and MCP server goes through undenia-gateway" in (
        capsys.readouterr().out
    )
    assert run_check(settings, "--otel") == 1
    out = capsys.readouterr().out
    assert "telemetry does not use OTLP/gRPC" in out
    assert "telemetry.traces is not true" in out
    assert "no Authorization header" in out
    gateway_env(
        monkeypatch,
        GOOGLE_GEMINI_BASE_URL="https://generativelanguage.googleapis.com",
        GEMINI_API_KEY="AIza-looking-key",
        GOOGLE_API_KEY="x",
    )
    assert run_check(settings) == 1
    out = capsys.readouterr().out
    assert f"bypass: GOOGLE_GEMINI_BASE_URL is not at {GW}" in out
    assert "warning: GEMINI_API_KEY looks like a Google API key" in out
    assert "warning: GOOGLE_API_KEY set" in out
    assert run_check(settings, "--skip-env") == 0


def test_check_merges_system_settings(
    settings: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    system = tmp_path / "system.json"
    system.write_text(
        json.dumps(
            {
                "security": {"auth": {"selectedType": "gemini-api-key"}},
                "mcp": {"allowed": ["files"]},
                "mcpServers": {
                    "files": {"command": "undenia-gateway", "args": ["mcp-stdio", "--", "x"]}
                },
                "telemetry": {"enabled": False},
            }
        )
    )
    monkeypatch.setenv("GEMINI_CLI_SYSTEM_SETTINGS_PATH", str(system))
    assert run_check(settings, "--skip-env") == 0
    assert "every model call" in capsys.readouterr().out
    # Checking the system file itself does not merge it twice.
    assert sg.main(["--settings", str(system), "check", "--skip-env"]) == 0


def test_merge_settings() -> None:
    user = {"a": {"b": 1, "c": 2}, "mcpServers": {"x": {"command": "u", "args": ["1"]}}, "l": [1]}
    system = {"a": {"b": 3}, "mcpServers": {"x": {"command": "s"}}, "l": [2]}
    assert sg.merge_settings(user, system) == {
        "a": {"b": 3, "c": 2},
        "mcpServers": {"x": {"command": "s"}},
        "l": [2],
    }


def test_check_settings_problems() -> None:
    doc: dict[str, Any] = {
        "security": {"auth": {"selectedType": "gemini-api-key", "enforcedType": "vertex-ai"}},
        "telemetry": {
            "enabled": True,
            "otlpHeaders": {"Authorization": "Bearer literal"},
            "outfile": "/tmp/x",
            "otlpProtocol": "grpc",
            "otlpEndpoint": "http://elsewhere:4317",
            "traces": True,
        },
        "mcp": {"excluded": ["off"]},
        "mcpServers": {
            "a": {"command": "npx"},
            "b": {"httpUrl": f"{GW}/mcp/b", "headers": {"Authorization": "Bearer $T"}},
            "c": {
                "command": "undenia-gateway",
                "args": ["mcp-stdio"],
                "env": {"UNDENIA_GATEWAY_TOKEN": "literal"},
            },
            "d": "x",
            "off": {"command": "npx"},
        },
    }
    assert sg.check_settings(doc, GW, otel=True) == [
        "security.auth.enforcedType is 'vertex-ai', not 'gemini-api-key'",
        "MCP server 'a' (stdio) is not wrapped by mcp-stdio",
        "MCP server 'c' holds the gateway token in clear (env)",
        "MCP server 'd' is not an object",
        "telemetry.logPrompts is not false: prompts, answers and tool arguments and results "
        "are exported in clear",
        "telemetry.otlpHeaders holds a credential in clear",
        "telemetry is not enabled, or goes to a file",
        "telemetry.otlpEndpoint is not on the gateway's host (http://elsewhere:4317)",
    ]
    allowed = {"mcp": {"allowed": []}, "mcpServers": {"a": {"command": "npx"}}}
    assert "MCP server 'a' (stdio) is not wrapped by mcp-stdio" not in sg.check_settings(
        allowed, GW
    )


def test_check_without_gateway_url() -> None:
    assert sg.is_proxied(
        {"httpUrl": "https://gw/mcp/x", "headers": {"Authorization": "Bearer $T"}}, None
    )
    assert not sg.is_proxied({"httpUrl": "https://gw/mcp/x"}, None)
    assert sg.is_wrapped({"command": "/usr/bin/undenia-gateway", "args": ["mcp-stdio"]})
    assert not sg.is_wrapped({"command": "undenia-gateway", "args": ["serve"]})
    doc = {
        "telemetry": {
            "enabled": True,
            "logPrompts": False,
            "otlpProtocol": "grpc",
            "otlpEndpoint": "http://anywhere:4317",
            "traces": True,
            "otlpHeaders": {"Authorization": "Bearer ${UNDENIA_GATEWAY_TOKEN}"},
        }
    }
    assert sg.check_settings(doc, None, otel=True) == [
        "security.auth.selectedType is None, not 'gemini-api-key'"
    ]


def test_literal_credentials() -> None:
    assert sg.literal_credentials({"X-Goog-Api-Key": "k"})
    assert not sg.literal_credentials({"Authorization": "Bearer ${T}", "X-Team": "blue"})
    assert not sg.literal_credentials(None)


def test_report_lines() -> None:
    report = sg.Report(wrapped=["b", "a"], notes=["n"])
    assert report.lines() == ["wrapped with undenia-gateway mcp-stdio: a, b", "n"]
