# SPDX-License-Identifier: Apache-2.0
"""The configuration files: what they keep, what they send and how."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

import checks
from tests.conftest import ROOT

CONFIG_FILES = sorted((ROOT / "config").glob("*.yaml"))
ALL_YAML = [
    *CONFIG_FILES,
    ROOT / "helm" / "values.yaml",
    ROOT / "examples" / "compose" / "compose.yaml",
]


def versions() -> dict[str, tuple[str, str]]:
    out = {}
    for line in (ROOT / "e2e" / "otelcol-versions.txt").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            name, version, digest = line.split()
            out[name] = (version, digest)
    return out


def test_receiver_detection_list_is_read(detect_keys: list[str]) -> None:
    # Guards the parser: these three conventions are what the receiver maps.
    for key in ("gen_ai.operation.name", "openinference.span.kind", "ai.operationId"):
        assert key in detect_keys


def test_filter_matches_the_receiver(undenia_cfg: dict[str, Any], detect_keys: list[str]) -> None:
    conds = checks.filter_conditions(undenia_cfg)
    assert len(conds) == 1, "one condition: drop when no detected attribute is present"
    assert checks.parse_condition(conds[0]) == [[(k, True) for k in detect_keys]]


def test_whole_traces_policy_matches_the_receiver(
    whole_traces_cfg: dict[str, Any], detect_keys: list[str]
) -> None:
    conds = checks.tail_policy_conditions(whole_traces_cfg)
    assert [checks.parse_condition(c) for c in conds] == [[[(k, False)]] for k in detect_keys]


def test_helm_values_carry_the_same_pipeline(
    undenia_cfg: dict[str, Any], helm_values: dict[str, Any]
) -> None:
    cfg = helm_values["config"]
    assert cfg["processors"] == undenia_cfg["processors"]
    assert cfg["exporters"] == undenia_cfg["exporters"]
    assert cfg["service"] == undenia_cfg["service"]


def test_fragment_only_adds(undenia_cfg: dict[str, Any]) -> None:
    """Merged with the team's file, it must not replace any of their settings."""
    assert set(undenia_cfg) == {"processors", "exporters", "service"}
    assert set(undenia_cfg["service"]) == {"pipelines"}
    assert set(undenia_cfg["service"]["pipelines"]) == {"traces/undenia"}
    for section in ("processors", "exporters"):
        assert all(name.endswith("/undenia") for name in undenia_cfg[section])
    pipeline = undenia_cfg["service"]["pipelines"]["traces/undenia"]
    assert pipeline == {
        "receivers": ["otlp"],
        "processors": ["filter/undenia", "batch/undenia"],
        "exporters": ["otlphttp/undenia"],
    }


def test_overlay_only_swaps_the_filter(whole_traces_cfg: dict[str, Any]) -> None:
    assert set(whole_traces_cfg) == {"processors", "service"}
    assert list(whole_traces_cfg["processors"]) == ["tail_sampling/undenia"]
    assert whole_traces_cfg["service"] == {
        "pipelines": {"traces/undenia": {"processors": ["tail_sampling/undenia", "batch/undenia"]}}
    }
    ts = whole_traces_cfg["processors"]["tail_sampling/undenia"]
    # No probabilistic or rate-limiting policy in front of the gateway.
    assert [p["type"] for p in ts["policies"]] == ["ottl_condition"]
    assert ts["decision_cache"]["sampled_cache_size"] > ts["num_traces"]


def test_exporter_sends_the_token_safely(undenia_cfg: dict[str, Any]) -> None:
    exp = undenia_cfg["exporters"]["otlphttp/undenia"]
    assert exp["traces_endpoint"] == "${env:UNDENIA_ENDPOINT}/v1/otlp/traces"
    assert "?" not in exp["traces_endpoint"], "never a token in the URL"
    assert exp["headers"] == {"Authorization": "Bearer ${env:UNDENIA_TOKEN}"}
    assert exp["encoding"] == "proto"
    assert exp["compression"] == "gzip"


def test_exporter_never_blocks_or_grows_unbounded(undenia_cfg: dict[str, Any]) -> None:
    exp = undenia_cfg["exporters"]["otlphttp/undenia"]
    queue = exp["sending_queue"]
    assert queue["enabled"] is True
    assert 0 < queue["queue_size"] <= 10_000
    assert "block_on_overflow" not in queue, "a full queue drops, it never blocks the receiver"
    assert exp["retry_on_failure"]["enabled"] is True
    assert int(exp["timeout"].rstrip("s")) <= 30


def test_no_debug_exporter_anywhere() -> None:
    """The debug exporter at detailed verbosity would print span content."""
    for path in ALL_YAML:
        assert "debug" not in (checks.load_yaml(path).get("exporters") or {}), path


@pytest.mark.parametrize("path", ALL_YAML, ids=lambda p: p.name)
def test_spdx_header_and_no_secret(path: Path) -> None:
    text = path.read_text()
    assert text.startswith("# SPDX-License-Identifier: Apache-2.0")
    assert not re.search(r"ugw1\.[A-Za-z0-9_-]{8,}", text), "no gateway token in examples"
    assert not re.search(r"\b[0-9a-f]{64}\b", text)


def test_helm_values_use_contrib_and_a_secret(helm_values: dict[str, Any]) -> None:
    assert helm_values["image"]["repository"] == "otel/opentelemetry-collector-contrib"
    assert helm_values["command"]["name"] == "otelcol-contrib"
    envs = {e["name"]: e for e in helm_values["extraEnvs"]}
    assert envs["UNDENIA_TOKEN"]["valueFrom"]["secretKeyRef"]["key"] == "token"
    assert "value" not in envs["UNDENIA_TOKEN"]
    assert envs["UNDENIA_ENDPOINT"]["value"].startswith(("http://", "https://"))


def test_compose_example() -> None:
    compose = checks.load_yaml(ROOT / "examples" / "compose" / "compose.yaml")
    svc = compose["services"]["otel-collector"]
    image, _, tag = svc["image"].partition(":")
    assert image == "otel/opentelemetry-collector-contrib"
    assert tag == versions()["locked"][0]
    for mount in svc["volumes"]:
        src = mount.split(":")[0]
        assert (ROOT / "examples" / "compose" / src).resolve().is_file(), src
        assert mount.endswith(":ro")
    assert all(p.startswith("127.0.0.1:") for p in svc["ports"])
    env = svc["environment"]
    assert env["UNDENIA_TOKEN"].startswith("${UNDENIA_TOKEN:?")
    assert svc["read_only"] is True
    example = (ROOT / "examples" / "compose" / "env.example").read_text()
    assert re.search(r"^UNDENIA_TOKEN=$", example, re.M), "no token value in the example"


def test_versions_file() -> None:
    v = versions()
    assert set(v) == {"lowest", "locked"}
    for version, digest in v.values():
        assert re.fullmatch(r"\d+\.\d+\.\d+", version)
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
    lowest = tuple(int(x) for x in v["lowest"][0].split("."))
    locked = tuple(int(x) for x in v["locked"][0].split("."))
    assert lowest < locked
    for path in CONFIG_FILES:
        if "Tested with" in path.read_text():
            assert v["lowest"][0] in path.read_text(), path


GENAI_SPAN = st.sampled_from(
    [
        {"gen_ai.operation.name": "chat"},
        {"gen_ai.system": "openai"},
        {"llm.request.type": "chat"},
        {"gen_ai.agent.name": "a"},
        {"gen_ai.tool.name": "t"},
        {"openinference.span.kind": "LLM"},
        {"ai.operationId": "ai.toolCall"},
        {"gen_ai.provider.name": "anthropic"},
        {"gen_ai.agent.id": "x"},
    ]
)
OTHER_ATTRS = st.dictionaries(
    st.text(min_size=1, max_size=30).filter(
        lambda k: k not in checks.receiver_detect_keys(checks.TABLES_RS.read_text())
    ),
    st.text(max_size=20),
    max_size=6,
)


@given(OTHER_ATTRS, GENAI_SPAN)
def test_filter_keeps_every_span_the_receiver_reads(
    other: dict[str, str], genai: dict[str, str]
) -> None:
    conds = checks.filter_conditions(checks.load_yaml(ROOT / "config" / "undenia.yaml"))
    assert not checks.filter_drops(conds, {**other, **genai})
    assert checks.filter_drops(conds, other)


@given(st.lists(OTHER_ATTRS, max_size=5), st.lists(GENAI_SPAN, max_size=2))
def test_whole_traces_keeps_traces_with_a_genai_span(
    others: list[dict[str, str]], genai: list[dict[str, str]]
) -> None:
    conds = checks.tail_policy_conditions(
        checks.load_yaml(ROOT / "config" / "undenia-whole-traces.yaml")
    )
    assert checks.tail_keeps(conds, [*others, *genai]) == bool(genai)
