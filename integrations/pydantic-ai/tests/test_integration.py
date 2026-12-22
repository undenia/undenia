# SPDX-License-Identifier: Apache-2.0
"""The helper with a real Pydantic AI agent and the fake provider (no network, no key)."""

from __future__ import annotations

import contextlib
import json

import app
import fake_provider
from openai import AsyncOpenAI
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai import Agent
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from conftest import Collector
from undenia_pydantic_ai import instrument

TOKEN = "gateway-token-for-tests"


def model(url: str, name: str = "gpt-e2e") -> OpenAIChatModel:
    client = AsyncOpenAI(base_url=url, api_key="unused", max_retries=0)
    return OpenAIChatModel(name, provider=OpenAIProvider(openai_client=client))


def run_scenario(url: str) -> None:
    """Tool call, failed tool call, fallback (the shapes of e2e/app.py)."""
    agent = Agent(model(url), name=app.AGENT_NAME, instructions=app.SYSTEM_TEXT, retries=0)

    @agent.tool_plain
    def lookup_invoice(customer: str, note: str) -> str:
        return app.TOOL_RESULT

    @agent.tool_plain
    def charge_card(customer: str, note: str) -> str:
        raise RuntimeError(app.TOOL_ERROR)

    assert "ANSWER-MARK" in agent.run_sync(app.PROMPT_TEXT).output
    with contextlib.suppress(RuntimeError):
        agent.run_sync(app.CHARGE_PROMPT)
    fallback = Agent(
        FallbackModel(model(url, "always-fails"), model(url, "gpt-backup")), name="backup_agent"
    )
    assert "ANSWER-MARK" in fallback.run_sync(app.FALLBACK_PROMPT).output


def test_every_call_names_its_agent(
    provider_url: str,
    memory: tuple[TracerProvider, InMemorySpanExporter],
    collector: Collector,
) -> None:
    provider, exporter = memory
    inst = instrument(collector.url, TOKEN, tracer_provider=provider, timeout=1)
    run_scenario(provider_url)
    spans = exporter.get_finished_spans()
    calls = [
        s
        for s in spans
        if s.attributes
        and (
            s.attributes.get("gen_ai.operation.name") == "chat"
            or "gen_ai.tool.name" in s.attributes
            or "gen_ai.request.model" in s.attributes
        )
    ]
    assert len(calls) >= 6
    names = {
        (s.attributes or {}).get("gen_ai.request.model", "tool"): (s.attributes or {}).get(
            "gen_ai.agent.name"
        )
        for s in calls
    }
    assert names["gpt-e2e"] == app.AGENT_NAME
    assert names["tool"] == app.AGENT_NAME
    # The fallback's failed attempt (2.x) and answer name the agent too.
    assert names["gpt-backup"] == "backup_agent"
    if "always-fails" in names:
        assert names["always-fails"] == "backup_agent"
    assert inst.force_flush(5000)
    assert inst.stats().exported_spans == len(spans)
    assert inst.stats().errors == 0


def test_content_is_captured_for_the_gateway_to_hash(
    provider_url: str,
    memory: tuple[TracerProvider, InMemorySpanExporter],
    collector: Collector,
) -> None:
    provider, exporter = memory
    instrument(collector.url, TOKEN, tracer_provider=provider, timeout=1)
    run_scenario(provider_url)
    attrs = [dict(s.attributes or {}) for s in exporter.get_finished_spans()]
    tool = next(a for a in attrs if a.get("gen_ai.tool.name") == "lookup_invoice")
    args = tool.get("gen_ai.tool.call.arguments", tool.get("tool_arguments"))
    assert isinstance(args, str)
    assert json.loads(args) == fake_provider.TOOL_ARGS
    chat = next(a for a in attrs if "gen_ai.input.messages" in a)
    assert app.PROMPT_TEXT in str(chat["gen_ai.input.messages"])


def test_exports_to_the_gateway_route_with_the_token(
    provider_url: str, collector: Collector
) -> None:
    inst = instrument(collector.url, TOKEN, service_name="billing", service_version="3.1")
    try:
        run_scenario(provider_url)
        assert inst.force_flush(5000)
    finally:
        inst.shutdown()
        Agent.instrument_all(False)
    assert collector.requests
    for path, headers, _ in collector.requests:
        lower = {k.lower(): v for k, v in headers.items()}
        assert path == "/v1/otlp/traces"
        assert lower["authorization"] == f"Bearer {TOKEN}"
        assert lower["content-encoding"] == "gzip"
        assert lower["content-type"] == "application/x-protobuf"
        assert TOKEN not in path
    names = {s.name for s in collector.spans()}
    assert any(n.startswith("chat ") for n in names)
    stats = inst.stats()
    assert stats.exported_spans == len(collector.spans())
    assert stats.failed_spans == 0
