# SPDX-License-Identifier: Apache-2.0
"""Microsoft Agent Framework → undenia-gateway with Agent Framework's own setup only.

No Undenia package: ``configure_otel_providers()`` builds the OTLP/HTTP
exporter from the standard variables, and ``ENABLE_SENSITIVE_DATA`` puts the
prompts, answers, tool arguments and results on the spans, which the gateway
hashes at reception::

    export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
    export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
    # A literal space: Agent Framework reads this variable itself and does
    # not decode %20 (the standard OpenTelemetry SDK form).
    export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer <gateway token>"
    export ENABLE_SENSITIVE_DATA=true
    export OTEL_SERVICE_NAME=invoice-app
    python plain_otel.py

The model goes through the gateway's LLM proxy too (``OPENAI_BASE_URL`` =
the gateway's ``/openai/v1`` route, ``OPENAI_API_KEY`` = the gateway token),
so the gateway also records what it observed, signed with its own key.
"""

from __future__ import annotations

import asyncio
import os

from agent_framework import Agent, tool
from agent_framework.observability import configure_otel_providers
from agent_framework.openai import OpenAIChatClient
from opentelemetry import trace

configure_otel_providers()


@tool
def lookup_invoice(query: str) -> str:
    """Look an invoice up."""
    return f"EXAMPLE-RESULT invoice for {query}: 42"


async def main() -> None:
    client = OpenAIChatClient(
        model="gpt-e2e",
        api_key=os.environ["OPENAI_API_KEY"],
        base_url=os.environ["OPENAI_BASE_URL"],
    )
    agent = Agent(
        client=client,
        name="invoice_agent",
        id="invoice-agent-1",
        instructions="Answer tersely.",
        tools=[lookup_invoice],
    )
    print((await agent.run("EXAMPLE-PROMPT what does alice owe?")).text)


asyncio.run(main())
trace.get_tracer_provider().shutdown()  # type: ignore[attr-defined]
