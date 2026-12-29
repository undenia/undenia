# SPDX-License-Identifier: Apache-2.0
"""An Agno app that runs the four cases of the story.

With the documented setup (``examples/invoice_agent.py``'s ``setup_tracing()``):

1. a model call that asks for ``lookup_invoice``, the tool call and the model
   call that answers;
2. the same, streamed;
3. a failed model call (the model ``always-fails`` gets a 400);
4. a failed tool call: ``charge_card`` raises; the error goes back to the
   model, which answers.

Seven model calls (one failed), three tool calls (one failed). Every prompt and tool result is a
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

from agno.agent import Agent
from agno.models.openai import OpenAIChat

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


def lookup_invoice(customer: str, note: str = "") -> str:
    """Look an invoice up by customer."""
    return TOOL_RESULT


def charge_card(customer: str, note: str = "") -> str:
    """Charge the customer's card."""
    raise RuntimeError(TOOL_ERROR)


def build(model: str) -> Any:
    return Agent(
        name="invoice_agent",
        model=OpenAIChat(id=model, base_url=os.environ["OPENAI_BASE_URL"], max_retries=0),
        tools=[lookup_invoice, charge_card],
        instructions=SYSTEM,
        telemetry=False,
    )


def turn(prompt: str, stream: bool = False) -> str:
    """A question, the tool calls the model asks for, and the answer."""
    agent = build(os.environ.get("MODEL_ID", "gpt-e2e"))
    if stream:
        return "".join(
            str(e.content or "") for e in agent.run(prompt, stream=True) if e.event == "RunContent"
        )
    return str(agent.run(prompt).content)


def run_cases() -> list[str]:
    """The four cases; the answers of the three that answer."""
    answers = [turn(PROMPT), turn(STREAM_PROMPT, stream=True)]
    failed = build(FAIL_MODEL).run(FAIL_PROMPT)
    if getattr(failed.status, "value", failed.status) != "ERROR":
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
