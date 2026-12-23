# SPDX-License-Identifier: Apache-2.0
"""The helper with a real Agent Framework agent and the fake provider (no network, no key)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import app
import fake_provider
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from conftest import AF_VERSION, Collector
from undenia_agent_framework import instrument

TOKEN = "gateway-token-for-tests"


@pytest.fixture(autouse=True)
def _provider_env(provider_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", provider_url)
    monkeypatch.setenv("OPENAI_API_KEY", "unused")


def run_cases(*cases: str) -> None:
    async def go() -> None:
        for case in cases:
            assert await app.run_case(case), case

    asyncio.run(go())


def calls(exporter: InMemorySpanExporter) -> list[dict[str, Any]]:
    out = []
    for s in exporter.get_finished_spans():
        a = dict(s.attributes or {})
        if a.get("gen_ai.operation.name") in ("chat", "execute_tool"):
            out.append(a)
    return out


def test_every_call_names_its_agent(
    memory: tuple[TracerProvider, InMemorySpanExporter], collector: Collector
) -> None:
    _, exporter = memory
    inst = instrument(collector.url, TOKEN, timeout=1)
    run_cases(*[c for c in app.CASES if c != "stream"])
    found = calls(exporter)
    assert len(found) == 10
    for a in found:
        assert a["gen_ai.agent.id"] == app.AGENT_ID
        assert a["gen_ai.agent.name"] == app.AGENT_NAME
    exporter.clear()
    run_cases("stream")
    streamed = calls(exporter)
    assert len(streamed) == 3
    if AF_VERSION >= (1, 2, 2):
        assert all(a["gen_ai.agent.id"] == app.AGENT_ID for a in streamed)
    else:
        # Gap: Agent Framework < 1.2.2 starts the spans of a streamed run
        # without a parent; nothing links them to their agent.
        assert all("gen_ai.agent.id" not in a for a in streamed)
    assert inst.force_flush(5000)
    assert inst.stats().errors == 0


def test_content_is_captured_for_the_gateway_to_hash(
    memory: tuple[TracerProvider, InMemorySpanExporter], collector: Collector
) -> None:
    _, exporter = memory
    instrument(collector.url, TOKEN, timeout=1)
    run_cases("tool")
    found = calls(exporter)
    tool = next(a for a in found if a["gen_ai.operation.name"] == "execute_tool")
    assert json.loads(str(tool["gen_ai.tool.call.arguments"])) == fake_provider.TOOL_ARGS
    assert str(tool["gen_ai.tool.call.result"]).startswith(app.TOOL_RESULT)
    chat = next(a for a in found if a["gen_ai.operation.name"] == "chat")
    assert app.PROMPT in str(chat["gen_ai.input.messages"])


def test_without_sensitive_data_nothing_is_captured(
    memory: tuple[TracerProvider, InMemorySpanExporter], collector: Collector
) -> None:
    """Agent Framework's default: the events would only say that content was missing."""
    _, exporter = memory
    instrument(collector.url, TOKEN, timeout=1, sensitive_data=False)
    run_cases("tool")
    for a in calls(exporter):
        assert "gen_ai.input.messages" not in a
        assert "gen_ai.tool.call.arguments" not in a
        assert a["gen_ai.agent.id"] == app.AGENT_ID


def test_exports_to_the_gateway_route_with_the_token(collector: Collector) -> None:
    inst = instrument(collector.url, TOKEN, service_name="billing", service_version="3.1")
    run_cases("tool", "tool-error")
    assert inst.force_flush(5000)
    assert collector.requests
    for path, headers, _ in collector.requests:
        lower = {k.lower(): v for k, v in headers.items()}
        assert path == "/v1/otlp/traces"
        assert lower["authorization"] == f"Bearer {TOKEN}"
        assert lower["content-encoding"] == "gzip"
        assert lower["content-type"] == "application/x-protobuf"
        assert TOKEN not in path
    names = {s.name for s in collector.spans()}
    assert {"chat gpt-e2e", "execute_tool lookup_invoice", "execute_tool charge_card"} <= names
    stats = inst.stats()
    assert stats.exported_spans == len(collector.spans())
    assert stats.failed_spans == 0
