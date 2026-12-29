# SPDX-License-Identifier: Apache-2.0
"""A smolagents agent, recorded by Undenia.

The setup the guide documents (``docs/.../guides/smolagents.md``): the OpenInference
instrumentation of smolagents and the standard OTLP/HTTP exporter, pointed at the
OpenTelemetry receiver of ``undenia-gateway``::

    export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
    export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"
    export OTEL_SERVICE_NAME=invoice-agent
    python examples/invoice_agent.py

Nothing here imports Undenia.
"""

from __future__ import annotations

import os

from openinference.instrumentation.smolagents import SmolagentsInstrumentor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from smolagents import OpenAIServerModel, ToolCallingAgent, tool

MODEL = os.environ.get("MODEL_ID", "gpt-4o-mini")


def setup_tracing() -> TracerProvider:
    """Send smolagents's spans to undenia-gateway, from a background thread.

    The exporter reads its endpoint, headers, timeout and compression from the
    ``OTEL_EXPORTER_OTLP_TRACES_*`` variables; ``OTEL_SERVICE_NAME`` names the
    application.
    """
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    SmolagentsInstrumentor().instrument(tracer_provider=provider)
    return provider


@tool
def lookup_invoice(customer: str, note: str = "") -> str:
    """Look an invoice up by customer.

    Args:
        customer: The customer's name.
        note: Anything worth noting.
    """
    return f"{customer} owes 42 EUR"


def build_agent() -> ToolCallingAgent:
    model = OpenAIServerModel(
        model_id=MODEL,
        api_base=os.environ.get("OPENAI_BASE_URL"),
        api_key=os.environ.get("OPENAI_API_KEY"),
    )
    return ToolCallingAgent(tools=[lookup_invoice], model=model, max_steps=4, verbosity_level=0)


def main() -> None:
    provider = setup_tracing()
    print(build_agent().run("How much does alice owe on invoice 77?"))
    provider.shutdown()  # sends the spans still queued


if __name__ == "__main__":
    main()
