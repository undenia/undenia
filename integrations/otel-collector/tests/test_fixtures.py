# SPDX-License-Identifier: Apache-2.0
"""What the real Collector forwarded to the gateway (captured by e2e/run.py).

The fixture is the request otelcol-contrib 0.167.0 sent with
config/undenia.yaml after e2e/app.py ran behind it: prompts and answers are
the placeholder marks of e2e/app.py and of the fake provider. Refresh with
``e2e/run.py ... --fixtures tests/fixtures/forwarded``.
"""

from __future__ import annotations

from typing import Any

import pytest

import app
import checks
from tests.conftest import FIXTURES


@pytest.fixture(scope="module")
def spans() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for path in sorted((FIXTURES / "forwarded").glob("*.pb")):
        out += checks.otlp_spans(path.read_bytes())
    return out


def test_only_genai_spans_with_everything_the_receiver_reads(
    spans: list[dict[str, Any]], detect_keys: list[str]
) -> None:
    problems = checks.check_forwarded(
        spans,
        "invoice-app-capture",
        "2.3.0",
        detect_keys=detect_keys,
        dropped_names=app.NON_GENAI_SPANS,
        dropped_marks=app.NON_GENAI_MARKS,
    )
    assert problems == []


def test_the_filter_agrees_with_the_fixture(
    spans: list[dict[str, Any]], undenia_cfg: dict[str, Any]
) -> None:
    conds = checks.filter_conditions(undenia_cfg)
    assert not any(checks.filter_drops(conds, s["attributes"]) for s in spans)
    assert checks.filter_drops(conds, {"http.route": "/invoices/{id}", "user.email": "x"})
    assert checks.filter_drops(conds, {"db.system.name": "postgresql", "db.query.text": "x"})


def test_resource_scope_and_schema_are_preserved(spans: list[dict[str, Any]]) -> None:
    res = spans[0]["resource"]
    assert res["deployment.environment.name"] == "e2e"
    assert res["telemetry.sdk.language"] == "python"
    schemas = {s["scope_schema_url"] for s in spans}
    assert "https://opentelemetry.io/schemas/1.37.0" in schemas
    scopes = {s["scope"]["name"] for s in spans}
    assert "undenia.e2e.collector" in scopes


def test_content_reaches_the_gateway_for_hashing(spans: list[dict[str, Any]]) -> None:
    """The Collector forwards content unchanged: the gateway hashes it on arrival."""
    tool = next(s for s in spans if s["name"] == "execute_tool lookup_invoice")
    assert tool["attributes"]["gen_ai.tool.call.arguments"] == app.TOOL_ARGS
    assert tool["attributes"]["gen_ai.tool.call.result"] == app.TOOL_RESULT
    failed = next(s for s in spans if s["name"] == "execute_tool charge_card")
    assert failed["status"] == {"code": 2, "message": app.TOOL_ERROR}
    assert [e["name"] for e in failed["events"]] == ["exception"]
    chat = [s for s in spans if s["attributes"].get("gen_ai.input.messages")]
    assert any(app.PROMPT_TEXT in str(s["attributes"]["gen_ai.input.messages"]) for s in chat)


def test_ids_and_times_are_preserved(spans: list[dict[str, Any]]) -> None:
    assert len({s["trace_id"] for s in spans}) == 1
    assert all(len(s["span_id"]) == 16 and s["start"] <= s["end"] for s in spans)
