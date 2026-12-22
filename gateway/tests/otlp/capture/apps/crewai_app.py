# SPDX-License-Identifier: Apache-2.0
"""CrewAI crew (one agent, one task, one tool), traced by OpenInference.

CrewAI's own telemetry goes to CrewAI's servers (turned off here); teams
that want OpenTelemetry use ``openinference-instrumentation-crewai`` for the
crew, agent, task and tool spans, plus the OpenInference instrumentor of the
model client CrewAI uses (its native OpenAI provider: the ``openai`` SDK).
"""

from __future__ import annotations

import os

from _otel import setup
from crewai import LLM, Agent, Crew, Task
from crewai.tools import tool
from openinference.instrumentation.crewai import CrewAIInstrumentor
from openinference.instrumentation.openai import OpenAIInstrumentor

provider = setup("crewai-app")
CrewAIInstrumentor().instrument(tracer_provider=provider)
OpenAIInstrumentor().instrument(tracer_provider=provider)


@tool("lookup_invoice")
def lookup_invoice(query: str) -> str:
    """Look an invoice up."""
    return f"CANARY-RESULT-7203 for {query}"


llm = LLM(model="openai/gpt-e2e", base_url=os.environ["OPENAI_BASE_URL"], api_key="fixture-key")
agent = Agent(
    role="invoice_agent",
    goal="CANARY-GOAL-7201 answer billing questions",
    backstory="CANARY-BACKSTORY-7204 a careful clerk",
    tools=[lookup_invoice],
    llm=llm,
    max_iter=3,
    verbose=False,
)
task = Task(
    description="CANARY-PROMPT-7202 what does the customer owe?",
    expected_output="CANARY-EXPECTED-7205 an amount",
    agent=agent,
)
result = Crew(agents=[agent], tasks=[task], verbose=False).kickoff()
if "CANARY-ANSWER" not in str(result):
    raise SystemExit(f"unexpected answer: {str(result)[:200]}")
provider.shutdown()
