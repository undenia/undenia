# SPDX-License-Identifier: Apache-2.0
"""The DSPy programs that the tests, the fixtures and the e2e script run."""

from __future__ import annotations

from typing import Any

import dspy

from .fake_openai import FAKE_KEY

PROMPT_TEXT = "PROMPT-MARK-2290 plan the review of robert"
SYSTEM_TEXT = "SYSTEM-MARK-4471 you are the payroll desk"
RESULT_TEXT = "RESULT-MARK-6157 robert earns plenty"
TOOL_ERROR_TEXT = "FAILURE-MARK-9034 robert is not in the database"

RAN: list[str] = []


def lookup(query: str) -> str:
    """Look up payroll data."""
    RAN.append(query)
    return RESULT_TEXT


def broken(query: str) -> str:
    """Always fails."""
    RAN.append(query)
    raise ValueError(TOOL_ERROR_TEXT)


# DSPy 3.5 gives tools natively to the models it knows: this one is.
def lm(url: str, *, model: str = "openai/gpt-4o-mini", cache: bool = False) -> Any:
    return dspy.LM(
        model, api_base=url, api_key=FAKE_KEY, num_retries=0, model_type="chat", cache=cache
    )


class PayrollReview(dspy.Module):  # type: ignore[misc]
    """The outermost module: its class names the agent."""

    def __init__(self) -> None:
        super().__init__()
        signature = dspy.Signature("question -> answer", SYSTEM_TEXT)
        self.answer = dspy.ChainOfThought(signature)

    def forward(self, question: str) -> Any:
        return self.answer(question=question)


def ask(program: Any) -> str:
    return str(program(question=PROMPT_TEXT).answer)


def agent() -> Any:
    return dspy.ReAct(dspy.Signature("question -> answer", SYSTEM_TEXT), tools=[lookup])
