# SPDX-License-Identifier: Apache-2.0
"""What agentgateway sends, from requests captured with the real binary.

The fixtures are the OTLP requests agentgateway (lowest and locked releases)
sent with ``config/undenia-tracing-content.yaml`` during ``e2e/run.py
--capture``: the traffic of ``scenario.run_traffic`` (fake provider, MCP
server and A2A agent, so every content string is a test marker). Refresh
them with ``e2e/run.py ... --capture tests/fixtures/spans``.
"""

from __future__ import annotations

import json

import pytest

import checks
import fakes
import scenario
from tests.conftest import SPANS, fixture_spans, fixture_versions

VERSIONS = fixture_versions()


def test_lowest_and_locked_are_captured() -> None:
    rows = [
        ln.split()
        for ln in (SPANS.parent.parent.parent / "e2e" / "agentgateway-versions.txt")
        .read_text()
        .splitlines()
        if ln and not ln.startswith("#")
    ]
    assert sorted(r[1] for r in rows) == VERSIONS


@pytest.mark.parametrize("version", VERSIONS)
def test_resource_names_agentgateway(version: str) -> None:
    spans = fixture_spans(version)
    assert spans
    for s in spans:
        assert s["resource"]["service.name"] == "agentgateway"
        assert s["resource"]["service.version"] == version
        assert s["scope"]["name"] == "agentgateway"


@pytest.mark.parametrize("version", VERSIONS)
def test_filter_sends_only_model_and_tool_calls(version: str, detect_keys: list[str]) -> None:
    spans = fixture_spans(version)
    requests = [s for s in spans if not s["parent_span_id"]]
    llm = [s for s in requests if "gen_ai.operation.name" in s["attributes"]]
    tools = [s for s in requests if "gen_ai.tool.name" in s["attributes"]]
    assert len(llm) == 3
    assert len(tools) == 4
    assert len(requests) == 7  # no initialize, tools/list, notification or A2A span
    assert not any("a2a.method" in s["attributes"] for s in spans)
    # Every other span is a child of one of these requests.
    ids = {s["span_id"] for s in requests}
    assert all(s["parent_span_id"] in ids for s in spans if s["parent_span_id"])
    assert len(checks.detected(requests, detect_keys)) == 7


@pytest.mark.parametrize("version", VERSIONS)
def test_model_call_spans(version: str) -> None:
    llm = [s for s in fixture_spans(version) if "gen_ai.operation.name" in s["attributes"]]
    for s in llm:
        a = s["attributes"]
        assert a["gen_ai.operation.name"] == "chat"
        assert a["gen_ai.provider.name"] == "openai"
        assert a["gen_ai.agent.id"] == scenario.DECLARED_AGENT
        prompt = json.loads(a["gen_ai.input.messages"])
        assert prompt == [{"role": "user", "content": scenario.CLIENT_MARKS["prompt"]}]
    answered = [s for s in llm if "gen_ai.output.messages" in s["attributes"]]
    assert len(answered) == 2
    failed = [s for s in llm if s["attributes"]["gen_ai.request.model"] == fakes.FAILING_MODEL]
    assert len(failed) == 1
    flagged = failed[0]["status"]["code"] == 2
    assert flagged == (checks.version_tuple(version) >= checks.ERROR_STATUS_SINCE)


@pytest.mark.parametrize("version", VERSIONS)
def test_which_tool_span_the_receiver_records(version: str) -> None:
    spans = fixture_spans(version)
    recorded = checks.recorded_tool_spans(spans)
    assert sorted(s["attributes"]["gen_ai.tool.name"] for s in recorded) == [
        "charge_card",
        "lookup_invoice",
        "nonexistent",
        "refund_payment",
    ]
    if checks.version_tuple(version) >= checks.CHILD_TOOL_SPAN_SINCE:
        # The outbound span to the MCP target: no content attributes, no agent.
        for s in recorded:
            assert s["parent_span_id"]
            assert s["attributes"]["agentgateway.outbound.subtype"] == "Mcp"
            assert s["attributes"]["mcp.target"] == "billing"
            assert not set(checks.CONTENT_ATTRIBUTES) & set(s["attributes"])
    else:
        # The request span itself, with the content attributes.
        for s in recorded:
            assert not s["parent_span_id"]
            assert "gen_ai.tool.call.arguments" in s["attributes"]
            assert s["attributes"]["gen_ai.agent.id"] == scenario.DECLARED_AGENT


@pytest.mark.parametrize("version", VERSIONS)
def test_tool_span_contents(version: str) -> None:
    requests = [
        s
        for s in fixture_spans(version)
        if not s["parent_span_id"] and "gen_ai.tool.name" in s["attributes"]
    ]
    by_tool = {s["attributes"]["gen_ai.tool.name"]: s["attributes"] for s in requests}
    lookup = by_tool["lookup_invoice"]
    assert json.loads(lookup["gen_ai.tool.call.arguments"]) == scenario.TOOL_ARGS
    assert json.loads(lookup["gen_ai.tool.call.result"])["isError"] is False
    assert lookup["mcp.target"] == "billing"
    assert json.loads(by_tool["charge_card"]["gen_ai.tool.call.result"])["isError"] is True
    unknown = by_tool["nonexistent"]
    assert unknown["mcp.error.code"] == -32602
    assert "gen_ai.tool.call.result" not in unknown
    # No span status for a tool that failed: the receiver cannot tell (design).
    assert all(s["status"]["code"] == 0 for s in requests)


@pytest.mark.parametrize("version", VERSIONS)
def test_no_secret_and_content_only_in_known_attributes(version: str) -> None:
    raw = b"".join(p.read_bytes() for p in sorted(SPANS.glob(f"agentgateway-{version}-*.pb")))
    for secret in (scenario.PROVIDER_KEY, scenario.BILLING_BOT_ID, "ugw1."):
        assert secret.encode() not in raw
    allowed = {*checks.CONTENT_ATTRIBUTES, "mcp.error.message"}
    marks = {**fakes.MARKS, **scenario.CLIENT_MARKS}
    for s in fixture_spans(version):
        for key, value in s["attributes"].items():
            if key in allowed:
                continue
            text = json.dumps(value)
            assert not [m for m in marks.values() if m in text], (s["name"], key)
        assert not [m for m in marks.values() if m in s["status"]["message"]]
