# SPDX-License-Identifier: Apache-2.0
"""Anthropic client instrumented by OpenLLMetry, with a ``@tool``-decorated tool.

The cases of ``_traceloop.py`` on the Messages API (plain and streamed),
against the fake provider's ``/v1/messages``.
"""

from __future__ import annotations

from typing import Any

from _traceloop import (
    FAIL_MODEL,
    MODEL,
    PROMPT,
    RESULT,
    SYSTEM,
    TOOL_ERROR,
    init,
    provider_root,
    shutdown,
)

init("openllmetry-anthropic-app")

import anthropic
from traceloop.sdk.decorators import agent, tool

client = anthropic.Anthropic(api_key="fixture-key", base_url=provider_root(), max_retries=0)
TOOLS: list[Any] = [
    {
        "name": "lookup_invoice",
        "description": "Look an invoice up.",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    }
]


@tool(name="lookup_invoice")
def lookup_invoice(query: str) -> str:
    return f"{RESULT} for {query}"


@tool(name="lookup_invoice")
def lookup_invoice_offline(query: str) -> str:
    raise RuntimeError(TOOL_ERROR)


def _call(messages: list[Any], stream: bool, model: str = MODEL) -> list[Any]:
    """One model call; the assistant's content blocks."""
    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": 256,
        "system": SYSTEM,
        "messages": messages,
        "tools": TOOLS,
    }
    if not stream:
        return [b.model_dump(exclude_none=True) for b in client.messages.create(**kwargs).content]
    with client.messages.stream(**kwargs) as s:
        final = s.get_final_message()
    return [b.model_dump(exclude_none=True) for b in final.content]


def _run(stream: bool, tool_fn: Any) -> str:
    messages: list[Any] = [{"role": "user", "content": PROMPT}]
    first = _call(messages, stream)
    messages.append({"role": "assistant", "content": first})
    results = []
    for block in first:
        if block["type"] != "tool_use":
            continue
        try:
            output, failed = tool_fn(**block["input"]), False
        except RuntimeError as e:
            output, failed = f"error: {e}", True
        results.append(
            {
                "type": "tool_result",
                "tool_use_id": block["id"],
                "content": output,
                "is_error": failed,
            }
        )
    messages.append({"role": "user", "content": results})
    return " ".join(b.get("text", "") for b in _call(messages, stream))


@agent(name="invoice_agent")
def main() -> None:
    answers = [_run(False, lookup_invoice), _run(True, lookup_invoice)]
    try:
        _call([{"role": "user", "content": PROMPT}], False, model=FAIL_MODEL)
        raise SystemExit("the failed model call did not fail")
    except anthropic.BadRequestError:
        pass
    answers.append(_run(False, lookup_invoice_offline))
    if not all("CANARY-ANSWER" in a for a in answers):
        raise SystemExit(f"unexpected answers: {answers}")


main()
shutdown()
