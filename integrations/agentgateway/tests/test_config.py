# SPDX-License-Identifier: Apache-2.0
"""The shipped configuration files: shape, consistency, and agreement with the receiver."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

import checks
import scenario
from tests.conftest import ROOT

CONFIG = ROOT / "config"
EXAMPLES = ROOT / "examples"
SHIPPED = [
    CONFIG / "undenia-tracing.yaml",
    CONFIG / "undenia-tracing-content.yaml",
    EXAMPLES / "otel" / "config.yaml",
    EXAMPLES / "chain" / "config.yaml",
]


def tracing(path: Path) -> dict[str, Any]:
    block = checks.load_yaml(path)["frontendPolicies"]["tracing"]
    assert isinstance(block, dict)
    return block


def routes(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    out = cfg["binds"][0]["listeners"][0]["routes"]
    assert isinstance(out, list)
    return out


def comment_text(path: Path) -> str:
    return "\n".join(ln for ln in path.read_text().splitlines() if ln.lstrip().startswith("#"))


def test_example_uses_the_tracing_fragment_unchanged() -> None:
    assert tracing(EXAMPLES / "otel" / "config.yaml") == tracing(CONFIG / "undenia-tracing.yaml")


def test_content_variant_only_adds_the_content_attributes() -> None:
    base = tracing(CONFIG / "undenia-tracing.yaml")
    content = tracing(CONFIG / "undenia-tracing-content.yaml")
    added = set(content["attributes"]) - set(base["attributes"])
    assert added == set(checks.CONTENT_ATTRIBUTES)
    for k, v in base["attributes"].items():
        assert content["attributes"][k] == v
    assert {k: v for k, v in content.items() if k != "attributes"} == {
        k: v for k, v in base.items() if k != "attributes"
    }


@pytest.mark.parametrize("path", [CONFIG / "undenia-tracing.yaml"], ids=lambda p: p.name)
def test_tracing_exports_to_the_receiver(path: Path) -> None:
    t = tracing(path)
    assert t["protocol"] == "http"
    assert t["path"] == "/v1/otlp/traces"
    assert t["randomSampling"] is True  # evidence is never sampled
    assert t["host"] == "$UNDENIA_OTLP_HOST"
    # The token travels in the Authorization header of the exports only.
    assert t["policies"]["backendAuth"] == {"key": "$UNDENIA_TOKEN"}
    assert "UNDENIA_TOKEN" not in t["host"] + t["path"]
    assert "mcp.methodName" in t["filter"] and "llm.provider" in t["filter"]
    assert t["attributes"]["gen_ai.agent.id"].startswith("coalesce(")


@pytest.mark.parametrize("path", SHIPPED, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_every_variable_is_documented_in_the_file(path: Path) -> None:
    body = "\n".join(ln for ln in path.read_text().splitlines() if not ln.lstrip().startswith("#"))
    used = checks.env_vars(body)
    assert used, "the file reads its addresses and secrets from the environment"
    doc = comment_text(path)
    for name in used:
        assert name in doc, f"{name} is not described in the header of {path.name}"
    # agentgateway expands variables in comments too: only names it is given.
    assert set(checks.env_vars(doc)) <= set(used)


def test_receiver_reads_what_agentgateway_sends(tables_rs: str, detect_keys: list[str]) -> None:
    # agentgateway's own attributes on model and MCP tool call spans.
    for key in ("gen_ai.operation.name", "gen_ai.provider.name", "gen_ai.tool.name"):
        assert key in detect_keys
    content = checks.receiver_content_attrs(tables_rs)
    for key in checks.CONTENT_ATTRIBUTES:
        assert key in content, f"the receiver no longer hashes {key}"
    assert re.search(r'agent_id: &\["gen_ai\.agent\.id"\]', tables_rs)


def test_chain_sends_everything_through_undenia_gateway() -> None:
    path = EXAMPLES / "chain" / "config.yaml"
    cfg = checks.load_yaml(path)
    text = path.read_text()
    assert "API_KEY" not in text  # provider keys stay on undenia-gateway
    assert "frontendPolicies" not in cfg  # no tracing: the gateway observes the calls
    seen = 0
    for route in routes(cfg):
        for backend in route["backends"]:
            if "mcp" in backend:
                for target in backend["mcp"]["targets"]:
                    assert target["mcp"]["host"].startswith("$UNDENIA_GATEWAY_URL/mcp/")
                    assert target["policies"]["backendAuth"]["key"] == "$UNDENIA_TOKEN_MCP"
                    seen += 1
            if "ai" in backend:
                ai = backend["ai"]
                assert ai["hostOverride"] == "$UNDENIA_GATEWAY_HOST"
                assert ai["pathPrefix"] == "/openai/v1"
                assert ai["policies"]["backendAuth"]["key"] == "$UNDENIA_TOKEN_MODELS"
                seen += 1
    assert seen == 2


def test_compose_runs_the_locked_image_with_the_chain_configuration() -> None:
    compose = checks.load_yaml(EXAMPLES / "compose" / "compose.yaml")
    svc = compose["services"]["agentgateway"]
    versions = {
        ln.split()[0]: ln.split()[1:]
        for ln in (ROOT / "e2e" / "agentgateway-versions.txt").read_text().splitlines()
        if ln and not ln.startswith("#")
    }
    version, _sha, digest = versions["locked"]
    assert svc["image"] == f"cr.agentgateway.dev/agentgateway:v{version}@{digest}"
    assert "../chain/config.yaml:/etc/agentgateway/config.yaml:ro" in svc["volumes"]
    chain_vars = checks.env_vars((EXAMPLES / "chain" / "config.yaml").read_text())
    assert set(svc["environment"]) == set(chain_vars)
    env_example = (EXAMPLES / "compose" / "env.example").read_text()
    for name in chain_vars:
        assert re.search(rf"^{name}=", env_example, re.M)
    assert svc["read_only"] is True


def test_versions_file() -> None:
    rows = [
        ln.split()
        for ln in (ROOT / "e2e" / "agentgateway-versions.txt").read_text().splitlines()
        if ln and not ln.startswith("#")
    ]
    assert [r[0] for r in rows] == ["lowest", "locked"]
    for _, version, sha, digest in rows:
        assert re.fullmatch(r"\d+\.\d+\.\d+", version)
        assert re.fullmatch(r"[0-9a-f]{64}", sha)
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
    assert checks.version_tuple(rows[0][1]) < checks.version_tuple(rows[1][1])
    assert checks.version_tuple(rows[0][1]) >= (1, 4)  # first release with tracing `filter`


def test_tests_change_only_ports_and_the_provider_address() -> None:
    shipped = checks.load_yaml(EXAMPLES / "otel" / "config.yaml")
    tested = scenario.otel_config("otel", 4321, 9999)
    assert tested["frontendPolicies"] == shipped["frontendPolicies"]
    assert tested["binds"][0]["port"] == 4321
    for got, want in zip(routes(tested), routes(shipped), strict=True):
        for b_got, b_want in zip(got["backends"], want["backends"], strict=True):
            if "ai" in b_got:
                assert b_got["ai"].pop("hostOverride") == "127.0.0.1:9999"
            assert b_got == b_want
        assert got.get("policies") == want.get("policies")
    content = scenario.otel_config("otel-content", 1, 2)["frontendPolicies"]["tracing"]
    assert content == tracing(CONFIG / "undenia-tracing-content.yaml")
    chain = scenario.chain_config(4321)
    chain["binds"][0]["port"] = 3000
    assert chain == checks.load_yaml(EXAMPLES / "chain" / "config.yaml")


def test_no_debug_logging_of_content() -> None:
    # Content attributes are only added to exported spans, never to access logs.
    for path in SHIPPED:
        cfg = checks.load_yaml(path)
        assert "accessLog" not in cfg.get("frontendPolicies", {})
        assert "logging" not in cfg.get("config", {})
