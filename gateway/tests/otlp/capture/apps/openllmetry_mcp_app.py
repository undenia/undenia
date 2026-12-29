# SPDX-License-Identifier: Apache-2.0
"""MCP client instrumented by OpenLLMetry, with OpenAI choosing the tool.

The cases of ``_traceloop.py``: the model (OpenAI client, instrumented too)
picks ``lookup_invoice`` from the tools an MCP server lists over stdio, the
app calls it with ``ClientSession.call_tool``; streamed the second time; a
failed model call; and a call to a second server whose ledger is offline
(the server answers ``isError``). Only the client process is traced.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from _traceloop import FAIL_MODEL, MODEL, PROMPT, SYSTEM, init, shutdown

init("openllmetry-mcp-app")

import openai
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from traceloop.sdk.decorators import agent

SERVER = str(Path(__file__).resolve().parent / "mcp_invoice_server.py")
client = openai.AsyncOpenAI(
    api_key="fixture-key", base_url=os.environ["OPENAI_BASE_URL"], max_retries=0
)


def _params(offline: bool) -> StdioServerParameters:
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    env["INVOICE_OFFLINE"] = "1" if offline else "0"
    return StdioServerParameters(command=sys.executable, args=[SERVER], env=env)


async def _chat(messages: list[Any], tools: list[Any], stream: bool, model: str = MODEL) -> Any:
    if not stream:
        r = await client.chat.completions.create(model=model, messages=messages, tools=tools)
        return r.choices[0].message.model_dump(exclude_none=True)
    text, calls = "", {}
    chunks = await client.chat.completions.create(
        model=model,
        messages=messages,
        tools=tools,
        stream=True,
        stream_options={"include_usage": True},
    )
    async for chunk in chunks:
        for choice in chunk.choices:
            text += choice.delta.content or ""
            for tc in choice.delta.tool_calls or []:
                c = calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                c["id"] = tc.id or c["id"]
                c["name"] = (tc.function and tc.function.name) or c["name"]
                c["arguments"] += (tc.function and tc.function.arguments) or ""
    message: dict[str, Any] = {"role": "assistant", "content": text or None}
    if calls:
        message["tool_calls"] = [
            {
                "id": c["id"],
                "type": "function",
                "function": {"name": c["name"], "arguments": c["arguments"]},
            }
            for c in calls.values()
        ]
    return message


async def _run(stream: bool, offline: bool) -> str:
    async with (
        stdio_client(_params(offline)) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        listed = await session.list_tools()
        tools = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description or "",
                    # mcp 2.x renamed `inputSchema`.
                    "parameters": getattr(t, "input_schema", None)
                    or getattr(t, "inputSchema", None),
                },
            }
            for t in listed.tools
        ]
        messages: list[Any] = [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": PROMPT},
        ]
        first = await _chat(messages, tools, stream)
        messages.append(first)
        for call in first.get("tool_calls", []):
            result = await session.call_tool(
                call["function"]["name"], json.loads(call["function"]["arguments"])
            )
            text = " ".join(getattr(c, "text", "") for c in result.content)
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": text})
        return str((await _chat(messages, tools, stream)).get("content"))


@agent(name="invoice_agent")
async def main() -> None:
    answers = [await _run(False, False), await _run(True, False)]
    try:
        await _chat([{"role": "user", "content": PROMPT}], [], False, model=FAIL_MODEL)
        raise SystemExit("the failed model call did not fail")
    except openai.BadRequestError:
        pass
    answers.append(await _run(False, True))
    if not all("CANARY-ANSWER" in a for a in answers):
        raise SystemExit(f"unexpected answers: {answers}")


asyncio.run(main())
shutdown()
