# SPDX-License-Identifier: Apache-2.0
"""Pydantic AI agent with one tool, instrumented with OpenTelemetry (GenAI conventions)."""

from __future__ import annotations

import os

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

provider = TracerProvider(resource=Resource.create({"service.name": "pydantic-ai-app"}))
provider.add_span_processor(SimpleSpanProcessor(OTLPSpanExporter()))
trace.set_tracer_provider(provider)
Agent.instrument_all()

model = OpenAIChatModel(
    "gpt-e2e",
    provider=OpenAIProvider(base_url=os.environ["OPENAI_BASE_URL"], api_key="fixture-key"),
)
agent = Agent(model, name="invoice_agent", instructions="SYSTEM-MARK be terse")


@agent.tool_plain
def lookup_invoice(query: str) -> str:
    """Look an invoice up."""
    return f"RESULT-MARK for {query}"


print(agent.run_sync("PROMPT-MARK what does alice owe?").output)
provider.shutdown()
