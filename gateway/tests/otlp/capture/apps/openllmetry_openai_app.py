# SPDX-License-Identifier: Apache-2.0
"""OpenAI client instrumented by OpenLLMetry, with a ``@tool``-decorated tool.

The app drives the tool loop itself (as teams do with the bare OpenAI
client): the cases of ``_traceloop.py``, plain and streamed Chat
Completions, a failed model call and a failed tool call.
"""

from __future__ import annotations

import json
import os
from typing import Any

from _traceloop import FAIL_MODEL, MODEL, PROMPT, RESULT, SYSTEM, TOOL_ERROR, init, shutdown

init("openllmetry-openai-app")

import openai
from traceloop.sdk.decorators import agent, tool

client = openai.OpenAI(api_key="fixture-key", base_url=os.environ["OPENAI_BASE_URL"], max_retries=0)
TOOLS: list[Any] = [
    {
        "type": "function",
        "function": {
            "name": "lookup_invoice",
            "description": "Look an invoice up.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    }
]


@tool(name="lookup_invoice")
def lookup_invoice(query: str) -> str:
    return f"{RESULT} for {query}"


@tool(name="lookup_invoice")
def lookup_invoice_offline(query: str) -> str:
    raise RuntimeError(TOOL_ERROR)


def _chat(messages: list[Any], stream: bool, model: str = MODEL) -> dict[str, Any]:
    """One model call; the assistant message as a dict."""
    if not stream:
        r = client.chat.completions.create(model=model, messages=messages, tools=TOOLS)
        return r.choices[0].message.model_dump(exclude_none=True)
    text, calls = "", {}
    chunks = client.chat.completions.create(
        model=model,
        messages=messages,
        tools=TOOLS,
        stream=True,
        stream_options={"include_usage": True},
    )
    for chunk in chunks:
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


def _run(stream: bool, tool_fn: Any) -> str:
    messages: list[Any] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": PROMPT},
    ]
    first = _chat(messages, stream)
    messages.append(first)
    for call in first.get("tool_calls", []):
        try:
            output = tool_fn(**json.loads(call["function"]["arguments"]))
        except RuntimeError as e:
            output = f"error: {e}"
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": output})
    return str(_chat(messages, stream).get("content"))


@agent(name="invoice_agent")
def main() -> None:
    answers = [_run(False, lookup_invoice), _run(True, lookup_invoice)]
    try:
        _chat([{"role": "user", "content": PROMPT}], False, model=FAIL_MODEL)
        raise SystemExit("the failed model call did not fail")
    except openai.BadRequestError:
        pass
    answers.append(_run(False, lookup_invoice_offline))
    if not all("CANARY-ANSWER" in a for a in answers):
        raise SystemExit(f"unexpected answers: {answers}")


main()
shutdown()
