# SPDX-License-Identifier: Apache-2.0
"""Strands Agents agent with one tool, using Strands' native OpenTelemetry.

Strands emits GenAI semantic-convention spans itself (``invoke_agent``,
``execute_event_loop_cycle``, ``chat``, ``execute_tool``); the team only
adds an OTLP exporter with ``StrandsTelemetry().setup_otlp_exporter()``.
Two fixtures: ``strands`` (default conventions, content in span events)
and ``strands-latest`` (``OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental``).
"""

from __future__ import annotations

import os

from strands import Agent, tool
from strands.models.openai import OpenAIModel
from strands.telemetry import StrandsTelemetry

# Strands builds the tracer provider (resource from OTEL_SERVICE_NAME and
# OTEL_RESOURCE_ATTRIBUTES) and makes it the global one.
telemetry = StrandsTelemetry().setup_otlp_exporter()


@tool
def lookup_invoice(query: str) -> str:
    """Look an invoice up.

    Args:
        query: what to look up.
    """
    return f"CANARY-RESULT-7403 for {query}"


model = OpenAIModel(
    client_args={"api_key": "fixture-key", "base_url": os.environ["OPENAI_BASE_URL"]},
    model_id="gpt-e2e",
)
agent = Agent(
    model=model,
    name="invoice_agent",
    agent_id="invoice-agent-1",
    system_prompt="CANARY-SYSTEM-7401 be terse",
    tools=[lookup_invoice],
    callback_handler=None,
)
result = agent("CANARY-PROMPT-7402 what does the customer owe?")
if "CANARY-ANSWER" not in str(result):
    raise SystemExit(f"unexpected answer: {str(result)[:200]}")
telemetry.tracer_provider.shutdown()
