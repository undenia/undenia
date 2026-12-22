# SPDX-License-Identifier: Apache-2.0
"""Runs a real OpenHands conversation against the fake provider."""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from .conftest import FakeProvider, tool_call

PROMPT = "PROMPT-MARK-5521 refactor the payroll module of alice"
NOTE = "NOTE-MARK-8812 salary of bob"
MCP_SERVER = Path(__file__).with_name("mcp_server.py")
ACP_SERVER = Path(__file__).with_name("acp_server.py")


def build_llm(provider: FakeProvider, *, stream: bool = False) -> Any:
    from openhands.sdk import LLM

    return LLM(
        model="openai/gpt-test",
        base_url=provider.url,
        api_key=SecretStr("provider-key-TEST-0001"),
        usage_id="agent",
        stream=stream,
        num_retries=0,
    )


def build_agent(
    provider: FakeProvider,
    *,
    mcp: bool | Sequence[str] = False,
    stream: bool = False,
    tools: Sequence[str] = ("write_note",),
) -> Any:
    from openhands.sdk import Agent
    from openhands.sdk.tool import Tool

    from . import ohtools  # noqa: F401 - registers write_note

    servers: dict[str, Any] = {}
    names = ["notes"] if mcp is True else list(mcp or [])
    for name in names:
        servers[name] = {"command": sys.executable, "args": [str(MCP_SERVER)]}
    llm = build_llm(provider, stream=stream)
    specs = [Tool(name=name) for name in tools]
    try:
        return Agent(llm=llm, tools=specs, mcp_config=servers)
    except ValueError:
        # Older releases take the `mcpServers` wrapper of the MCP JSON format.
        return Agent(llm=llm, tools=specs, mcp_config={"mcpServers": servers})


def run(
    provider: FakeProvider,
    workspace: Path,
    script: list[dict[str, Any] | int],
    *,
    callbacks: Sequence[Callable[[Any], None]] = (),
    mcp: bool | Sequence[str] = False,
    stream: bool = False,
    tools: Sequence[str] = ("write_note",),
    conversation_id: Any = None,
) -> Any:
    from openhands.sdk import Conversation

    provider.script.extend(script)
    agent = build_agent(provider, mcp=mcp, stream=stream, tools=tools)
    kwargs: dict[str, Any] = {}
    if stream:
        kwargs["token_callbacks"] = [lambda _chunk: None]
    conversation = Conversation(
        agent=agent,
        workspace=str(workspace),
        callbacks=list(callbacks),
        visualizer=None,
        conversation_id=conversation_id,
        **kwargs,
    )
    try:
        conversation.send_message(PROMPT)
        conversation.run()
    finally:
        conversation.close()
    return conversation


def run_acp(
    workspace: Path,
    *,
    callbacks: Sequence[Callable[[Any], None]] = (),
    conversation_id: Any = None,
) -> Any:
    """A conversation of OpenHands' ACPAgent with the fake ACP server of the tests."""
    from openhands.sdk import Conversation
    from openhands.sdk.agent import ACPAgent

    agent = ACPAgent(acp_command=[sys.executable, str(ACP_SERVER)])
    conversation = Conversation(
        agent=agent,
        workspace=str(workspace),
        callbacks=list(callbacks),
        visualizer=None,
        conversation_id=conversation_id,
    )
    try:
        conversation.send_message(PROMPT)
        conversation.run()
    finally:
        conversation.close()
    return conversation


def write_note(call_id: str, path: str, note: str = NOTE) -> dict[str, Any]:
    return {"tool_calls": [tool_call(call_id, "write_note", {"path": path, "note": note})]}


def finish(call_id: str = "call_finish") -> dict[str, Any]:
    return {"tool_calls": [tool_call(call_id, "finish", {"message": "ANSWER-MARK-4410 done"})]}
