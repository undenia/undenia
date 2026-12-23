# SPDX-License-Identifier: Apache-2.0
"""configure_dify.py against a fake of Dify's console API."""

from __future__ import annotations

import base64
import json

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import configure_dify as cd
from tests.conftest import TOKEN
from tests.fake_dify import PROVIDER, State, serve

GW = "http://undenia-gateway:8787"


def run(url: str, *args: str) -> tuple[int, list[str]]:
    out: list[str] = []
    code = cd.run(["--dify", url, *args], out=out.append)
    return code, out


def test_model_installs_the_plugin_and_adds_the_model(dify: str, state: State) -> None:
    code, out = run(dify, "model", "--gateway", GW, "--model", "gpt-ci", "--set-default")
    assert code == 0, out
    assert state.plugins == {"langgenius/openai_api_compatible": "0.0.93"}
    (cred,) = state.credentials.values()
    assert cred["model"] == "gpt-ci"
    assert cred["model_type"] == "llm"
    assert cred["name"] == cd.CREDENTIAL_NAME
    creds = cred["credentials"]
    assert creds["endpoint_url"] == f"{GW}/openai/v1"
    assert creds["api_key"] == TOKEN
    assert creds["endpoint_model_name"] == "gpt-ci"
    assert creds["function_calling_type"] == "tool_call"
    assert creds["stream_function_calling"] == "supported"
    assert state.default_model == {"model_type": "llm", "provider": PROVIDER, "model": "gpt-ci"}
    assert any("installed" in line for line in out)
    assert all(TOKEN not in line for line in out)


def test_model_again_updates_the_same_credential(dify: str, state: State) -> None:
    assert run(dify, "model", "--gateway", GW, "--model", "m")[0] == 0
    first = dict(state.credentials)
    code, out = run(
        dify, "model", "--gateway", "http://gw2:8787", "--model", "m", "--endpoint-model", "up-m"
    )
    assert code == 0
    assert state.credentials.keys() == first.keys()
    (cred,) = state.credentials.values()
    assert cred["credentials"]["endpoint_url"] == "http://gw2:8787/openai/v1"
    assert cred["credentials"]["endpoint_model_name"] == "up-m"
    switch = f"/console/api/workspaces/current/model-providers/{PROVIDER}/models/credentials/switch"
    assert switch not in [p for _m, p, _ in state.calls]  # already the current credential
    assert any("already installed" in line for line in out)
    assert any("updated" in line for line in out)


def test_model_again_switches_back_to_the_gateway_credential(dify: str, state: State) -> None:
    assert run(dify, "model", "--gateway", GW, "--model", "m")[0] == 0
    state.credentials["cred-other"] = {"model": "m", "name": "other", "credentials": {}}
    state.current["m"] = "cred-other"
    assert run(dify, "model", "--gateway", GW, "--model", "m")[0] == 0
    assert state.current["m"] == "cred-1"


def test_plugin_installation_failure_is_reported(dify: str, state: State) -> None:
    state.install_status = ["failed"]
    state.install_message = "no space left"
    code, _ = run(dify, "model", "--gateway", GW)
    assert code == 2
    assert not state.credentials


def test_plugin_installation_timeout(state: State, monkeypatch: pytest.MonkeyPatch) -> None:
    state.install_status = ["running"]
    monkeypatch.setattr("configure_dify.time.sleep", lambda _s: None)
    with serve(state) as url:
        console = cd.Console(url, cd.Secrets())
        console.login(state.email, state.password)
        with pytest.raises(cd.DifyError, match="still 'running'"):
            cd.ensure_plugin(console, cd.DEFAULT_PLUGIN, timeout=0, out=lambda _l: None)


def test_mcp_adds_then_updates(dify: str, state: State) -> None:
    code, out = run(dify, "mcp", "--gateway", GW, "--server", "notes")
    assert code == 0, out
    (provider,) = state.mcp.values()
    assert provider["server_url"] == f"{GW}/mcp/notes"
    assert provider["server_identifier"] == "notes"
    assert provider["headers"] == {"Authorization": f"Bearer {TOKEN}"}
    assert provider["configuration"] == {"timeout": 30, "sse_read_timeout": 300}
    assert out[-1] == "MCP server notes: 2 tool(s) echo, explode"
    code, out = run(dify, "mcp", "--gateway", GW, "--server", "notes", "--name", "Notes")
    assert code == 0
    assert len(state.mcp) == 1
    assert next(iter(state.mcp.values()))["name"] == "Notes"
    assert "updated" in out[0]


def test_mcp_that_needs_oauth_is_reported(
    dify: str, state: State, capsys: pytest.CaptureFixture[str]
) -> None:
    state.mcp_auth = {"authorization_url": "https://auth.example.com/authorize"}
    assert run(dify, "mcp", "--gateway", GW, "--server", "notes")[0] == 2
    assert "OAuth" in capsys.readouterr().err


def test_trace_adds_then_updates(dify: str, state: State) -> None:
    code, out = run(dify, "trace", "--gateway", GW, "--app", "app-1")
    assert code == 0, out
    config = state.trace_configs["app-1"]
    assert config["tracing_provider"] == "otel"
    assert config["tracing_config"]["endpoint"] == f"{GW}/v1/otlp/traces"
    assert json.loads(config["tracing_config"]["headers"]) == {"Authorization": f"Bearer {TOKEN}"}
    assert config["tracing_config"]["service_name"] == "dify-app-app-1"
    assert state.trace["app-1"] == {
        "enabled": True,
        "tracing_provider": "otel",
        "capture_content": True,
    }
    code, out = run(
        dify, "trace", "--gateway", GW, "--app", "app-1", "--service-name", "s", "--no-content"
    )
    assert code == 0
    assert "updated" in out[0]
    assert state.trace_configs["app-1"]["tracing_config"]["service_name"] == "s"
    assert state.trace["app-1"]["capture_content"] is False


def test_trace_on_old_dify_says_which_release(
    dify: str, state: State, capsys: pytest.CaptureFixture[str]
) -> None:
    state.trace_supported = False
    code, _ = run(dify, "trace", "--gateway", GW, "--app", "app-1")
    assert code == 2
    assert "Dify 1.20 or newer" in capsys.readouterr().err


def test_check_finds_bypasses(dify: str, state: State) -> None:
    assert run(dify, "check", "--gateway", GW) == (0, ["nothing bypasses the gateway"])
    run(dify, "model", "--gateway", GW, "--model", "good")
    run(dify, "mcp", "--gateway", GW, "--server", "notes")
    assert run(dify, "check", "--gateway", GW)[0] == 0
    state.credentials["cred-x"] = {
        "model": "direct",
        "name": "direct",
        "credentials": {"endpoint_url": "https://api.example.com/v1"},
    }
    state.current["direct"] = "cred-x"
    state.mcp["mcp-x"] = {
        "id": "mcp-x",
        "server_identifier": "raw",
        "server_url": "https://mcp.example.com/mcp",
        "name": "raw",
    }
    state.other_providers = [
        {"provider": "langgenius/openai/openai", "custom_configuration": {"status": "active"}},
        {"provider": "langgenius/anthropic/anthropic", "system_configuration": {"enabled": True}},
        {"provider": "langgenius/x/x", "custom_configuration": {"status": "no-configure"}},
    ]
    code, out = run(dify, "check", "--gateway", GW)
    assert code == 1
    text = "\n".join(out)
    assert "model direct calls https://api.example.com" in text
    assert "MCP server raw calls https://mcp.example.com directly" in text
    assert "langgenius/openai/openai is configured" in text
    assert "anthropic/anthropic uses Dify's hosted credentials" in text
    assert "langgenius/x/x" not in text
    assert "model good" not in text


def test_login_falls_back_to_a_clear_password_for_dify_1_10(dify: str, state: State) -> None:
    state.base64_password = False
    assert run(dify, "check", "--gateway", GW)[0] == 0
    logins = [b for m, p, b in state.calls if p == "/console/api/login"]
    assert logins[0]["password"] == base64.b64encode(state.password.encode()).decode()
    assert logins[1]["password"] == state.password


def test_login_without_session_cookie(
    dify: str, state: State, capsys: pytest.CaptureFixture[str]
) -> None:
    state.no_cookie = True
    assert run(dify, "check", "--gateway", GW)[0] == 2
    assert "no session cookie" in capsys.readouterr().err


def test_bad_password(
    dify: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DIFY_PASSWORD", "wrong-password-1")
    assert run(dify, "check", "--gateway", GW)[0] == 2
    err = capsys.readouterr().err
    assert "HTTP 401 authentication_failed" in err
    assert "wrong-password-1" not in err


def test_server_error_on_login_is_not_retried(dify: str, state: State) -> None:
    state.fail["POST /console/api/login"] = 500
    assert run(dify, "check", "--gateway", GW)[0] == 2
    assert len([1 for _m, p, _b in state.calls if p == "/console/api/login"]) == 1


def test_setup(dify: str, state: State, monkeypatch: pytest.MonkeyPatch) -> None:
    assert run(dify, "setup") == (0, ["Dify is already set up"])
    state.setup_done = False
    monkeypatch.setenv("DIFY_EMAIL", "new@example.com")
    assert run(dify, "setup", "--name", "Ops") == (0, ["administrator created"])
    assert state.email == "new@example.com"


@pytest.mark.parametrize("missing", ["DIFY_PASSWORD", "UNDENIA_TOKEN", "DIFY_EMAIL"])
def test_missing_environment(
    dify: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], missing: str
) -> None:
    monkeypatch.delenv(missing)
    assert run(dify, "mcp", "--server", "notes")[0] == 2
    assert missing in capsys.readouterr().err


def test_unreachable_dify(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DIFY_EMAIL", "a@example.com")
    monkeypatch.setenv("DIFY_PASSWORD", "Passw0rd-test")
    assert cd.run(["--dify", "http://127.0.0.1:9", "--timeout", "2", "check"]) == 2
    assert "POST /login" in capsys.readouterr().err


def test_errors_never_echo_secrets(
    dify: str, state: State, capsys: pytest.CaptureFixture[str]
) -> None:
    state.echo_errors = True
    state.fail[
        f"POST /console/api/workspaces/current/model-providers/{PROVIDER}/models/credentials"
    ] = 400
    assert run(dify, "model", "--gateway", GW)[0] == 2
    err = capsys.readouterr().err
    assert "failure injected" in err
    assert TOKEN not in err
    assert "***" in err


def test_non_json_and_empty_answers() -> None:
    secrets = cd.Secrets()
    console = cd.Console("http://127.0.0.1:1", secrets)
    error = console._error("GET", "/x", 502, b"<html>bad gateway</html>")
    assert str(error) == "GET /x: HTTP 502"
    assert error.status == 502


def test_secrets_redaction_covers_base64() -> None:
    secrets = cd.Secrets()
    secrets.add("hunter2-pass", None, "")
    encoded = base64.b64encode(b"hunter2-pass").decode()
    assert secrets.redact(f"a hunter2-pass b {encoded}") == "a *** b ***"


@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    token=st.text(
        alphabet=st.characters(min_codepoint=33, max_codepoint=126), min_size=12, max_size=40
    ),
    password=st.text(
        alphabet=st.characters(min_codepoint=33, max_codepoint=126), min_size=12, max_size=40
    ),
)
def test_no_secret_in_any_output(
    token: str, password: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Whatever the token and password, no output carries them (errors echo request bodies)."""
    state = State(password=password, echo_errors=True)
    state.fail[
        f"POST /console/api/workspaces/current/model-providers/{PROVIDER}/models/credentials"
    ] = 400
    state.fail["POST /console/api/workspaces/current/tool-provider/mcp"] = 400
    monkeypatch.setattr("configure_dify.time.sleep", lambda _s: None)
    monkeypatch.setenv("DIFY_EMAIL", state.email)
    monkeypatch.setenv("DIFY_PASSWORD", password)
    monkeypatch.setenv("UNDENIA_TOKEN", token)
    capsys.readouterr()
    with serve(state) as url:
        outputs: list[str] = []
        for args in (["model"], ["mcp", "--server", "notes"], ["trace", "--app", "a1"], ["check"]):
            cd.run(["--dify", url, *args], out=outputs.append)
        state.base64_password = False
        cd.run(["--dify", url, "check"], out=outputs.append)
    captured = capsys.readouterr()
    text = "\n".join([*outputs, captured.out, captured.err])
    assert token not in text
    assert password not in text
    assert base64.b64encode(password.encode()).decode() not in text
