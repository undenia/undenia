# SPDX-License-Identifier: Apache-2.0
"""A LangGraph agent recorded by Undenia, runnable without any API key.

    pip install langchain-undenia langgraph
    export UNDENIA_ENDPOINT=unix:///run/undenia/sdk.sock   # or https://gateway.example.com
    python quickstart.py

The model is LangChain's fake chat model, so the script runs offline: swap
it for ``ChatOpenAI``, ``ChatAnthropic``... and nothing else changes. Each
model call becomes an ``llm.request`` / ``llm.response`` pair and the tool
call an ``mcp.call`` / ``mcp.result`` pair in the Undenia chain, with only
hashes of the messages, arguments and results.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from langchain_undenia import default_handler, undenia_config


@tool
def get_invoice(number: str) -> str:
    """Return the status of an invoice."""
    return f"invoice {number}: paid"


class ScriptedModel(GenericFakeChatModel):
    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Any:
        return self


def build_graph() -> Any:
    model = ScriptedModel(
        messages=iter(
            [
                AIMessage(
                    "",
                    tool_calls=[{"name": "get_invoice", "args": {"number": "F-1"}, "id": "c1"}],
                ),
                AIMessage("Invoice F-1 is paid."),
            ]
        )
    )

    def agent(state: MessagesState) -> dict[str, list[BaseMessage]]:
        return {"messages": [model.invoke(state["messages"])]}

    builder = StateGraph(MessagesState)
    builder.add_node("agent", agent)
    builder.add_node("tools", ToolNode([get_invoice]))
    builder.add_edge(START, "agent")
    builder.add_conditional_edges("agent", tools_condition)
    builder.add_edge("tools", "agent")
    return builder.compile(name="billing-agent")


def main() -> int:
    graph = build_graph()
    result = graph.invoke(
        {"messages": [HumanMessage("Is invoice F-1 paid?")]},
        # One line: the handler (from UNDENIA_ENDPOINT / UNDENIA_TOKEN) and the agent id.
        config=undenia_config("billing-agent", config={"configurable": {"thread_id": "demo"}}),
    )
    print(result["messages"][-1].content)
    handler = default_handler()
    handler.flush()
    stats = handler.stats
    print(
        f"declared: {stats.llm_calls} model calls, {stats.tool_calls} tool calls; "
        f"sent {stats.sent}, dropped {stats.dropped_queue_full + stats.dropped_after_retries}"
    )
    return 0 if stats.sent == stats.queued else 1


if __name__ == "__main__":
    raise SystemExit(main())
