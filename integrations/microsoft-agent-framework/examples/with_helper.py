# SPDX-License-Identifier: Apache-2.0
"""Microsoft Agent Framework → undenia-gateway with the ``undenia-agent-framework`` helper.

One call sets the exporter up, turns Agent Framework's instrumentation and
sensitive data on, and names the agent on every model and tool span::

    pip install undenia-agent-framework agent-framework-openai
    export UNDENIA_ENDPOINT=https://gateway.example.com UNDENIA_TOKEN=<gateway token>
    python with_helper.py

``OPENAI_BASE_URL`` / ``OPENAI_API_KEY`` point the model at the gateway's LLM
proxy (``/openai/v1``, with the gateway token as the key).
"""

from __future__ import annotations

import asyncio
import os

from agent_framework import Agent, tool
from agent_framework.openai import OpenAIChatClient

import undenia_agent_framework

undenia = undenia_agent_framework.instrument(service_name="invoice-app")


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
undenia.shutdown()
