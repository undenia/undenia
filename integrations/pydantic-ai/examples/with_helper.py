# SPDX-License-Identifier: Apache-2.0
"""Pydantic AI → undenia-gateway with the ``undenia-pydantic-ai`` helper.

One call sets the OTLP exporter up (gateway token header, bounded queue and
timeouts) and names the agent on every span::

    export UNDENIA_ENDPOINT=https://gateway.example.com
    export UNDENIA_TOKEN=<gateway token>
    python with_helper.py
"""

from __future__ import annotations

from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel

import undenia_pydantic_ai

undenia_pydantic_ai.instrument(service_name="invoice-app", service_version="1.0.0")

# The OpenAI client reads OPENAI_BASE_URL and OPENAI_API_KEY.
agent = Agent(OpenAIChatModel("gpt-e2e"), name="invoice_agent", instructions="Answer tersely.")


@agent.tool_plain
def lookup_invoice(customer: str, note: str) -> str:
    """Look an invoice up."""
    return f"EXAMPLE-RESULT invoice of {customer}: 42"


print(agent.run_sync("EXAMPLE-PROMPT what does alice owe?").output)
