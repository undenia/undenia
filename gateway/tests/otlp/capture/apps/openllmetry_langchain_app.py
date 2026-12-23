# SPDX-License-Identifier: Apache-2.0
"""LangGraph ReAct agent traced by OpenLLMetry's LangChain instrumentation.

The cases of ``_traceloop.py`` through LangGraph: ``invoke`` (plain),
``stream`` with a streaming model, a failed model call, and an agent whose
only tool raises (LangGraph's tool node hands the error back to the model).
"""

from __future__ import annotations

import os

from _traceloop import FAIL_MODEL, MODEL, PROMPT, RESULT, SYSTEM, TOOL_ERROR, init, shutdown

init("openllmetry-langchain-app")

import openai
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.prebuilt import create_react_agent


@tool
def lookup_invoice(query: str) -> str:
    """Look an invoice up."""
    return f"{RESULT} for {query}"


@tool("lookup_invoice")
def lookup_invoice_offline(query: str) -> str:
    """Look an invoice up."""
    raise RuntimeError(TOOL_ERROR)


def _model(streaming: bool = False, model: str = MODEL) -> ChatOpenAI:
    return ChatOpenAI(
        model=model,
        base_url=os.environ["OPENAI_BASE_URL"],
        api_key="fixture-key",
        max_retries=0,
        streaming=streaming,
        stream_usage=True,
    )


def _agent(streaming: bool, tool_fn: object) -> object:
    return create_react_agent(_model(streaming), [tool_fn], prompt=SYSTEM, name="invoice_agent")


answers = []
plain = _agent(False, lookup_invoice)
result = plain.invoke({"messages": [("user", PROMPT)]})  # type: ignore[attr-defined]
answers.append(str(result["messages"][-1].content))

streamed = _agent(True, lookup_invoice)
last = ""
for chunk in streamed.stream(  # type: ignore[attr-defined]
    {"messages": [("user", PROMPT)]}, stream_mode="values"
):
    last = str(chunk["messages"][-1].content)
answers.append(last)

try:
    _model(model=FAIL_MODEL).invoke([("user", PROMPT)])
    raise SystemExit("the failed model call did not fail")
except openai.BadRequestError:
    pass

offline = create_react_agent(
    _model(), [lookup_invoice_offline], prompt=SYSTEM, name="invoice_agent"
)
try:
    result = offline.invoke({"messages": [("user", PROMPT)]})
    answers.append(str(result["messages"][-1].content))
except RuntimeError:
    # LangGraph releases that re-raise tool errors by default.
    answers.append("CANARY-ANSWER (tool error raised)")

if not all("CANARY-ANSWER" in a for a in answers):
    raise SystemExit(f"unexpected answers: {answers}")
shutdown()
