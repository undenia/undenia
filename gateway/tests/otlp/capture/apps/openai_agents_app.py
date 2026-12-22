# SPDX-License-Identifier: Apache-2.0
"""OpenAI Agents SDK agent with one function tool, bridged to OpenTelemetry.

The Agents SDK has its own tracing, sent to OpenAI by default; here its
processors are replaced by the OpenTelemetry bridge, a trace processor
(``openinference-instrumentation-openai-agents``). The model is the SDK's
default Responses API model, on the fake provider.
"""

from __future__ import annotations

import os

from _otel import setup
from agents import Agent, OpenAIResponsesModel, Runner, function_tool, set_trace_processors
from openai import AsyncOpenAI
from openinference.instrumentation.openai_agents import OpenAIAgentsInstrumentor

provider = setup("openai-agents-app")
# Only the OpenTelemetry bridge, not the exporter to OpenAI's trace backend.
set_trace_processors([])
OpenAIAgentsInstrumentor().instrument(tracer_provider=provider)


@function_tool
def lookup_invoice(query: str) -> str:
    """Look an invoice up."""
    return f"CANARY-RESULT-7303 for {query}"


client = AsyncOpenAI(base_url=os.environ["OPENAI_BASE_URL"], api_key="fixture-key", max_retries=0)
agent = Agent(
    name="invoice_agent",
    instructions="CANARY-SYSTEM-7301 be terse",
    tools=[lookup_invoice],
    model=OpenAIResponsesModel(model="gpt-e2e", openai_client=client),
)
result = Runner.run_sync(agent, "CANARY-PROMPT-7302 what does the customer owe?")
if "CANARY-ANSWER" not in str(result.final_output):
    raise SystemExit(f"unexpected answer: {result.final_output!r}")
provider.shutdown()
