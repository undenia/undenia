# SPDX-License-Identifier: Apache-2.0
"""LangGraph ReAct agent with one tool, traced by OpenInference's LangChain instrumentor.

LangGraph has no OpenTelemetry output of its own; teams use OpenInference
(``openinference-instrumentation-langchain``), OpenLLMetry or LangSmith's
OTel mode. OpenInference is the one documented by most tracing backends.
"""

from __future__ import annotations

import os

from _otel import setup
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.prebuilt import create_react_agent
from openinference.instrumentation.langchain import LangChainInstrumentor

provider = setup("langgraph-app")
LangChainInstrumentor().instrument(tracer_provider=provider)


@tool
def lookup_invoice(query: str) -> str:
    """Look an invoice up."""
    return f"CANARY-RESULT-7103 for {query}"


model = ChatOpenAI(model="gpt-e2e", base_url=os.environ["OPENAI_BASE_URL"], max_retries=0)
agent = create_react_agent(
    model, [lookup_invoice], prompt="CANARY-SYSTEM-7101 be terse", name="invoice_agent"
)
result = agent.invoke({"messages": [("user", "CANARY-PROMPT-7102 what does the customer owe?")]})
if "CANARY-ANSWER" not in str(result["messages"][-1].content):
    raise SystemExit("unexpected answer")
provider.shutdown()
