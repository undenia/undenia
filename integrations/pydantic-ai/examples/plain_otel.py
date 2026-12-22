# SPDX-License-Identifier: Apache-2.0
"""Pydantic AI → undenia-gateway with the standard OpenTelemetry SDK only.

No Undenia package: the OTLP/HTTP exporter is configured by the standard
environment variables, and ``Agent.instrument_all()`` turns Pydantic AI's
spans on (prompts, answers, tool arguments and results included, which the
gateway hashes at reception)::

    export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
    export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"
    export OTEL_SERVICE_NAME=invoice-app
    python plain_otel.py

The model goes through the gateway's LLM proxy too (``OPENAI_BASE_URL`` =
the gateway's ``/openai/v1`` route, ``OPENAI_API_KEY`` = the gateway token),
so the gateway also records what it observed, signed with its own key.
"""

from __future__ import annotations

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(timeout=5)))
trace.set_tracer_provider(provider)
Agent.instrument_all()

# The OpenAI client reads OPENAI_BASE_URL and OPENAI_API_KEY.
agent = Agent(OpenAIChatModel("gpt-e2e"), name="invoice_agent", instructions="Answer tersely.")


@agent.tool_plain
def lookup_invoice(customer: str, note: str) -> str:
    """Look an invoice up."""
    return f"EXAMPLE-RESULT invoice of {customer}: 42"


print(agent.run_sync("EXAMPLE-PROMPT what does alice owe?").output)
provider.shutdown()
