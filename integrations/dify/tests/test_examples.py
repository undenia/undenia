# SPDX-License-Identifier: Apache-2.0
"""The Docker Compose example, its CI kit and the fake provider's script."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

import configure_dify as cd

ROOT = Path(__file__).parent.parent
COMPOSE = ROOT / "examples" / "compose"
CI = COMPOSE / "ci"


def load(path: Path) -> Any:
    return yaml.safe_load(path.read_text())


def fake_provider() -> ModuleType:
    spec = importlib.util.spec_from_file_location("fake_provider", CI / "fake_provider.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_override_adds_the_gateway_to_difys_network() -> None:
    override = load(COMPOSE / "docker-compose.undenia.yaml")
    gateway = override["services"]["undenia-gateway"]
    assert "networks" not in gateway  # Dify's default network
    assert gateway["build"]["dockerfile"] == "gateway/Dockerfile"
    assert gateway["ports"] == ["127.0.0.1:${UNDENIA_GATEWAY_PORT:-8787}:8787"]
    assert gateway["read_only"] is True
    ssrf = override["services"]["ssrf_proxy"]["environment"]
    assert ssrf["SSRF_PROXY_ALLOW_PRIVATE_DOMAINS"].endswith("undenia-gateway}")


@pytest.mark.parametrize("path", [COMPOSE / "gateway.yaml", CI / "gateway.yaml"])
def test_gateway_configs(path: Path) -> None:
    config = load(path)
    assert "undenia-gateway" in config["mcp"]["allowed_hosts"]
    assert config["auth"]["max_token_ttl_secs"] == 30 * 24 * 3600
    assert config["recording"]["store_bodies"] is False
    assert config["otlp"]["enabled"] is True
    assert [u["name"] for u in config["upstreams"]] == ["openai"]


def test_ci_kit_is_consistent() -> None:
    versions = dict(
        line.split()
        for line in (CI / "dify-versions.txt").read_text().splitlines()
        if line and not line.startswith("#")
    )
    assert versions["plugin"] == cd.DEFAULT_PLUGIN
    assert set(versions) == {"lowest", "otel-lowest", "locked", "plugin"}
    servers = {s["name"] for s in load(CI / "gateway.yaml")["mcp"]["servers"]}
    agent = load(CI / "agent-app.yml")
    tools = agent["model_config"]["agent_mode"]["tools"]
    assert {t["provider_id"] for t in tools} <= servers
    assert {t["tool_name"] for t in tools} == {"echo", "explode"}
    assert agent["model_config"]["model"]["provider"] == cd.PROVIDER
    direct = load(CI / "direct-app.yml")
    assert direct["model_config"]["model"]["name"] == "direct-ci"
    ci = load(CI / "docker-compose.ci.yaml")["services"]
    assert ci["fake-provider"]["network_mode"] == "service:undenia-gateway"
    assert ci["mcp-server"]["network_mode"] == "service:undenia-gateway"
    assert "network_mode" not in ci["direct-provider"]


def test_scripts_never_put_secrets_on_a_command_line() -> None:
    for script in ("setup.sh", "token.sh", "ci/run.sh"):
        text = (COMPOSE / script).read_text()
        assert text.startswith("#!/usr/bin/env bash\n")
        assert "set -euo pipefail" in text
        assert not re.search(r"--password|UNDENIA_TOKEN=\$\{?UNDENIA", text)


def _request(messages: list[dict[str, Any]], tools: list[str] | None = None) -> dict[str, Any]:
    return {
        "messages": messages,
        "tools": [{"type": "function", "function": {"name": n}} for n in tools or []],
    }


def test_fake_provider_plays_the_agent_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fp = fake_provider()
    monkeypatch.setattr(fp, "STATE", tmp_path / "progress")
    user = {"role": "user", "content": "DIFY-PROMPT call echo"}
    status, message = fp.plan(_request([user], ["echo", "explode"]))
    assert status == 200
    assert message["tool_calls"][0]["function"]["name"] == "echo"
    tool = {"role": "tool", "tool_call_id": "call_echo", "content": "x"}
    assert fp.plan(_request([user, message, tool], ["echo"]))[1]["content"] == fp.ANSWER
    failing = {"role": "user", "content": [{"type": "text", "text": "FAIL-TOOL now"}]}
    assert (
        fp.plan(_request([failing], ["notes_explode"]))[1]["tool_calls"][0]["function"]["name"]
        == "notes_explode"
    )
    assert fp.plan(_request([{"role": "user", "content": "FAIL-MODEL"}], ["echo"]))[0] == 500
    assert fp.plan(_request([user]))[1]["content"] == "example answer"
    assert fp.text_of(None) == ""
    assert fp.last_user([{"role": "system", "content": "s"}]) == ""


def test_fake_provider_without_the_tool_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fp = fake_provider()
    monkeypatch.setattr(fp, "STATE", tmp_path / "progress")
    status, message = fp.plan(_request([{"role": "user", "content": "hi"}], ["other"]))
    assert (status, message["content"]) == (200, fp.ANSWER)
    assert "no echo tool" in (tmp_path / "progress").read_text()
