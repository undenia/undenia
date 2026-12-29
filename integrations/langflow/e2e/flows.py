# SPDX-License-Identifier: Apache-2.0
"""The flows the tests run, built with Langflow's own Python API (``lfx``).

* ``invoice-agent``: Chat Input → Agent (OpenAI model, the built-in
  calculator and the tools of the ``records`` MCP server) → Chat Output.
* ``invoice-prompt``: Chat Input → Language Model (OpenAI) → Chat Output,
  the simplest model call.

Each flow is dumped to the JSON the Langflow UI exports, then uploaded to the
server. The model is picked from Langflow's provider list (``OpenAI``), so
the gateway is reached through the provider's ``OPENAI_BASE_URL`` variable,
as a team configures it once in Settings → Model Providers.
"""

from __future__ import annotations

from typing import Any

from lfx.components.input_output import ChatInput, ChatOutput
from lfx.components.models import LanguageModelComponent
from lfx.components.models_and_agents import AgentComponent, MCPToolsComponent
from lfx.graph import Graph

MODEL = "gpt-4o-mini"
SYSTEM_PROMPT = "CANARY-SYSTEM-1007 You are the invoice assistant of the accounting team."


def _model(name: str) -> list[dict[str, Any]]:
    return [{"name": name, "provider": "OpenAI", "icon": "OpenAI", "metadata": {}}]


def agent_flow(
    name: str = "invoice-agent",
    model: str = MODEL,
    mcp_server: str | None = "records",
    stream: bool = False,
) -> dict[str, Any]:
    """Chat Input → Agent (calculator + MCP tools) → Chat Output."""
    chat_in = ChatInput()
    agent = AgentComponent()
    tools: list[Any] = []
    if mcp_server is not None:
        mcp = MCPToolsComponent()
        mcp.set(mcp_server={"name": mcp_server, "config": {}})
        # Tool mode, as the "Tool Mode" switch of the UI: a "Toolset" output.
        mcp._append_tool_to_outputs_map()
        tools.append(mcp.to_toolkit)
    agent.set(
        input_value=chat_in.message_response,
        model=_model(model),
        system_prompt=SYSTEM_PROMPT,
        add_calculator_tool=True,
        add_current_date_tool=False,
        stream=stream,
        tools=tools,
    )
    chat_out = ChatOutput()
    chat_out.set(input_value=agent.message_response)
    flow: dict[str, Any] = Graph(start=chat_in, end=chat_out).dump(name=name)
    for node in flow["data"]["nodes"]:
        if node["data"]["type"] == "MCPTools":
            # What the UI saves for a component in tool mode.
            node["data"]["node"]["tool_mode"] = True
            outputs = node["data"]["node"]["outputs"]
            node["data"]["node"]["outputs"] = [
                o for o in outputs if o["name"] == "component_as_tool"
            ]
    return flow


def prompt_flow(
    name: str = "invoice-prompt", model: str = MODEL, stream: bool = False
) -> dict[str, Any]:
    """Chat Input → Language Model → Chat Output."""
    chat_in = ChatInput()
    llm = LanguageModelComponent()
    llm.set(input_value=chat_in.message_response, model=_model(model), stream=stream)
    chat_out = ChatOutput()
    chat_out.set(input_value=llm.text_response)
    flow: dict[str, Any] = Graph(start=chat_in, end=chat_out).dump(name=name)
    return flow
