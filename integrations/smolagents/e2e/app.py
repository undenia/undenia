# SPDX-License-Identifier: Apache-2.0
"""A smolagents app that runs the four cases of the story.

With the documented setup (``examples/invoice_agent.py``'s ``setup_tracing()``):

1. a model call that asks for ``lookup_invoice``, the tool call and the model
   call that answers;
2. the same, streamed;
3. a failed model call (the model ``always-fails`` gets a 400);
4. a failed tool call: ``charge_card`` raises; the error goes back to the
   model, which answers.

Seven model calls (one failed), six tool calls (one
failed; three are smolagents' own ``final_answer``). Every prompt and tool result is a
mark (:data:`MARKS`) that must never reach the chain in clear. Prints one JSON
line with ``elapsed`` (the agent's own time, before the final flush) for the
failure-isolation tests.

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

from smolagents import AgentError, OpenAIServerModel, ToolCallingAgent, tool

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


@tool
def lookup_invoice(customer: str, note: str = "") -> str:
    """Look an invoice up by customer.

    Args:
        customer: The customer's name.
        note: Anything worth noting.
    """
    return TOOL_RESULT


@tool
def charge_card(customer: str, note: str = "") -> str:
    """Charge the customer's card.

    Args:
        customer: The customer's name.
        note: Anything worth noting.
    """
    raise RuntimeError(TOOL_ERROR)


def build(model: str, stream: bool = False) -> Any:
    return ToolCallingAgent(
        tools=[lookup_invoice, charge_card],
        model=OpenAIServerModel(
            model_id=model,
            api_base=os.environ["OPENAI_BASE_URL"],
            api_key=os.environ["OPENAI_API_KEY"],
        ),
        instructions=SYSTEM,
        max_steps=4,
        stream_outputs=stream,
        verbosity_level=0,
    )


def turn(prompt: str, stream: bool = False) -> str:
    """A question, the tool calls the model asks for, and the answer."""
    model = os.environ.get("MODEL_ID", "gpt-e2e")
    return str(build(model, stream).run(prompt))


def run_cases() -> list[str]:
    """The four cases; the answers of the three that answer."""
    answers = [turn(PROMPT), turn(STREAM_PROMPT, stream=True)]
    try:
        build(FAIL_MODEL).run(FAIL_PROMPT)
    except AgentError:
        pass
    else:
        raise RuntimeError("the failed model call did not fail")
    answers.append(turn(CHARGE_PROMPT))
    return answers


def main() -> int:
    provider = invoice_agent.setup_tracing()
    started = time.monotonic()
    answers = run_cases()
    elapsed = time.monotonic() - started
    print(json.dumps({"elapsed": elapsed, "answers": len(answers)}), flush=True)
    provider.shutdown()
    return 0 if all(answers) else 1


if __name__ == "__main__":
    raise SystemExit(main())
