# SPDX-License-Identifier: Apache-2.0
"""An Agno agent, recorded by Undenia.

The setup the guide documents (``docs/.../guides/agno.md``): the OpenInference
instrumentation of Agno and the standard OTLP/HTTP exporter, pointed at the
OpenTelemetry receiver of ``undenia-gateway``::

    export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
    export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"
    export OTEL_SERVICE_NAME=invoice-agent
    python examples/invoice_agent.py

Nothing here imports Undenia.
"""

from __future__ import annotations

import os

from agno.agent import Agent
from agno.models.openai import OpenAIChat
from openinference.instrumentation.agno import AgnoInstrumentor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

MODEL = os.environ.get("MODEL_ID", "gpt-4o-mini")


def setup_tracing() -> TracerProvider:
    """Send Agno's spans to undenia-gateway, from a background thread.

    The exporter reads its endpoint, headers, timeout and compression from the
    ``OTEL_EXPORTER_OTLP_TRACES_*`` variables; ``OTEL_SERVICE_NAME`` names the
    application.
    """
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    AgnoInstrumentor().instrument(tracer_provider=provider)
    return provider


def lookup_invoice(customer: str, note: str = "") -> str:
    """Look an invoice up by customer."""
    return f"{customer} owes 42 EUR"


def build_agent() -> Agent:
    return Agent(
        name="invoice_agent",  # kept by the gateway as the declared agent
        model=OpenAIChat(id=MODEL, base_url=os.environ.get("OPENAI_BASE_URL")),
        tools=[lookup_invoice],
        telemetry=False,  # Agno's own usage statistics, unrelated to these spans
    )


def main() -> None:
    provider = setup_tracing()
    print(build_agent().run("How much does alice owe on invoice 77?").content)
    provider.shutdown()  # sends the spans still queued


if __name__ == "__main__":
    main()
