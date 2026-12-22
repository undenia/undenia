# SPDX-License-Identifier: Apache-2.0
"""Quickstart: an OpenAI Agents SDK app that records its activity in Undenia.

    export UNDENIA_ENDPOINT=unix:///run/undenia/sdk.sock   # or https://gateway.example.com
    export UNDENIA_TOKEN=...                               # gateway only
    export OPENAI_API_KEY=...                              # or OPENAI_BASE_URL for a gateway route
    python examples/quickstart.py "What is the weather in Paris?"

Every model call, tool call, handoff and guardrail of the run below is
declared to Undenia. Only hashes of the prompt, the answers and the tool
arguments and results leave the process. Tested in CI against a fake
provider (tests/test_examples.py).
"""

from __future__ import annotations

import asyncio
import sys

from agents import Agent, Runner, function_tool

import openai_agents_undenia


@function_tool
def get_weather(city: str) -> str:
    """Return the weather for a city."""
    return f"It is sunny in {city}."


async def main(question: str) -> str:
    # Reads UNDENIA_ENDPOINT and UNDENIA_TOKEN. With exclusive=True the
    # processor replaces the SDK's default exporter to the OpenAI dashboard;
    # leave it out to keep both.
    processor = openai_agents_undenia.install(exclusive=True)
    weather = Agent(name="Weather", instructions="Answer with the tool.", tools=[get_weather])
    triage = Agent(name="Triage", instructions="Hand weather questions off.", handoffs=[weather])
    try:
        result = await Runner.run(triage, question)
    finally:
        processor.force_flush()  # the SDK also flushes processors at exit
    return str(result.final_output)


if __name__ == "__main__":
    print(asyncio.run(main(" ".join(sys.argv[1:]) or "What is the weather in Paris?")))
