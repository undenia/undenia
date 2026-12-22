# SPDX-License-Identifier: Apache-2.0
"""Microsoft Agent Framework agent with one tool, using its native OpenTelemetry.

Agent Framework emits GenAI semantic-convention spans itself
(``invoke_agent``, ``chat``, ``execute_tool``); ``configure_otel_providers``
adds the OTLP exporters from the standard ``OTEL_EXPORTER_OTLP_*``
variables. Sensitive data (messages, tool arguments and results) is turned
on, as teams do to debug: the receiver hashes it.
"""

from __future__ import annotations

import asyncio
import os

from agent_framework import Agent, tool
from agent_framework.observability import configure_otel_providers
from agent_framework.openai import OpenAIChatClient
from opentelemetry import trace

configure_otel_providers(
    service_name="agent-framework-app", service_version="1.0.0", enable_sensitive_data=True
)


@tool
def lookup_invoice(query: str) -> str:
    """Look an invoice up."""
    return f"CANARY-RESULT-7503 for {query}"


async def main() -> None:
    client = OpenAIChatClient(
        model="gpt-e2e", api_key="fixture-key", base_url=os.environ["OPENAI_BASE_URL"]
    )
    agent = Agent(
        client=client,
        name="invoice_agent",
        id="invoice-agent-1",
        instructions="CANARY-SYSTEM-7501 be terse",
        tools=[lookup_invoice],
    )
    result = await agent.run("CANARY-PROMPT-7502 what does the customer owe?")
    if "CANARY-ANSWER" not in result.text:
        raise SystemExit(f"unexpected answer: {result.text[:200]!r}")


asyncio.run(main())
provider = trace.get_tracer_provider()
provider.shutdown()  # type: ignore[attr-defined]
