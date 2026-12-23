# SPDX-License-Identifier: Apache-2.0
"""An OpenLLMetry-traced app that runs the four cases of the story.

With the documented setup (``examples/invoice_agent.py``'s
``setup_tracing()``) and the OpenAI client, inside ``@agent(name=
"invoice_agent")``:

1. a model call that asks for ``lookup_invoice``, the tool call (``@tool``)
   and the model call that answers;
2. the same, streamed;
3. a failed model call (the model ``always-fails`` gets a 400);
4. a failed tool call: ``charge_card`` raises; the error goes back to the
   model, which answers.

Seven model calls (one failed), three tool calls (one failed). Every prompt
and tool result is a mark (:data:`MARKS`) that must never reach the chain in
clear. Prints one JSON line with ``elapsed`` (the agent's own time, before
the final flush) for the failure-isolation tests.

Environment: ``OPENAI_BASE_URL``, ``OPENAI_API_KEY``, ``MODEL_ID`` and the
``OTEL_*`` variables of the documented setup.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples"))

import openai
from traceloop.sdk.decorators import agent, tool

import invoice_agent

PROMPT = "CANARY-PROMPT-9701 what does alice owe?"
STREAM_PROMPT = "CANARY-STREAM-9702 what does alice owe, streamed?"
CHARGE_PROMPT = "CANARY-CHARGE-9703 CHARGE alice now"
FAIL_PROMPT = "CANARY-FAIL-9704 this call fails"
SYSTEM = "CANARY-SYSTEM-9705 be terse"
TOOL_RESULT = "CANARY-RESULT-9706 alice owes 42"
TOOL_ERROR = "CANARY-TOOLERROR-9707 card declined"
MARKS = (PROMPT, STREAM_PROMPT, CHARGE_PROMPT, FAIL_PROMPT, SYSTEM, TOOL_RESULT, TOOL_ERROR)
FAIL_MODEL = "always-fails"
TOOLS: list[Any] = [
    *invoice_agent.TOOLS,
    {
        "type": "function",
        "function": {
            "name": "charge_card",
            "description": "Charge the customer's card.",
            "parameters": {"type": "object", "properties": {"customer": {"type": "string"}}},
        },
    },
]


@tool(name="lookup_invoice")
def lookup_invoice(customer: str = "", note: str = "") -> str:
    return TOOL_RESULT


@tool(name="charge_card")
def charge_card(customer: str = "", note: str = "") -> str:
    raise RuntimeError(TOOL_ERROR)


def _model() -> str:
    return os.environ.get("MODEL_ID", "gpt-e2e")


def chat(
    client: openai.OpenAI, messages: list[Any], stream: bool, model: str | None = None
) -> dict[str, Any]:
    """One model call; the assistant message as a dict."""
    model = model or _model()
    if not stream:
        r = client.chat.completions.create(model=model, messages=messages, tools=TOOLS)
        return r.choices[0].message.model_dump(exclude_none=True)
    text = ""
    calls: dict[int, dict[str, str]] = {}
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
                if tc.function is not None:
                    c["name"] = tc.function.name or c["name"]
                    c["arguments"] += tc.function.arguments or ""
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


def turn(client: openai.OpenAI, prompt: str, stream: bool = False) -> str:
    """A question, the tool calls the model asks for, and the answer."""
    messages: list[Any] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": prompt},
    ]
    first = chat(client, messages, stream)
    messages.append(first)
    for call in first.get("tool_calls", []):
        fn = charge_card if call["function"]["name"] == "charge_card" else lookup_invoice
        try:
            output = fn(**json.loads(call["function"]["arguments"] or "{}"))
        except RuntimeError as e:
            output = f"error: {e}"
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": output})
    return str(chat(client, messages, stream).get("content") or "")


@agent(name="invoice_agent")
def run_cases(client: openai.OpenAI) -> list[str]:
    """The four cases; the answers of the three that answer."""
    answers = [turn(client, PROMPT), turn(client, STREAM_PROMPT, stream=True)]
    try:
        chat(client, [{"role": "user", "content": FAIL_PROMPT}], False, model=FAIL_MODEL)
    except openai.BadRequestError:
        pass
    else:
        raise RuntimeError("the failed model call did not fail")
    answers.append(turn(client, CHARGE_PROMPT))
    return answers


def main() -> int:
    invoice_agent.setup_tracing()
    client = openai.OpenAI(max_retries=0)
    started = time.monotonic()
    answers = run_cases(client)
    elapsed = time.monotonic() - started
    print(json.dumps({"elapsed": elapsed, "answers": len(answers)}), flush=True)
    invoice_agent.flush()
    return 0 if all(answers) else 1


if __name__ == "__main__":
    raise SystemExit(main())
