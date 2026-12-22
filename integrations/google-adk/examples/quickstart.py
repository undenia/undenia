# SPDX-License-Identifier: Apache-2.0
"""Quickstart: a Google ADK app that records its activity in Undenia.

    export UNDENIA_ENDPOINT=unix:///run/undenia/sdk.sock   # or https://gateway.example.com
    export UNDENIA_TOKEN=...                               # gateway only
    export GOOGLE_API_KEY=...                              # or Vertex AI settings
    python examples/quickstart.py "What is the weather in Paris?"

Every model call and tool call of the run below is declared to Undenia. Only
hashes of the prompt, the answers and the tool arguments and results leave
the process. Tested in CI against a fake Gemini API (tests/test_examples.py).
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from google_adk_undenia import UndeniaPlugin


def get_weather(city: str) -> dict[str, str]:
    """Return the weather for a city."""
    return {"forecast": f"It is sunny in {city}."}


root_agent = LlmAgent(
    name="weather_agent",
    model="gemini-2.5-flash",
    instruction="Answer weather questions with the get_weather tool.",
    tools=[get_weather],
)


def make_runner(plugin: UndeniaPlugin) -> Runner:
    session_service = InMemorySessionService()
    try:
        from google.adk.apps import App  # noqa: PLC0415 - ADK 1.14 and later
    except ImportError:  # older ADK: plugins go to the runner
        return Runner(
            app_name="weather_app",
            agent=root_agent,
            session_service=session_service,
            plugins=[plugin],
        )
    # Put UndeniaPlugin first: a plugin that answers a callback stops the
    # plugins after it from seeing that call.
    app = App(name="weather_app", root_agent=root_agent, plugins=[plugin])
    return Runner(app=app, session_service=session_service)


async def main(question: str) -> str:
    plugin = UndeniaPlugin()  # reads UNDENIA_ENDPOINT and UNDENIA_TOKEN
    runner = make_runner(plugin)
    session = await runner.session_service.create_session(app_name="weather_app", user_id="me")
    message = types.Content(role="user", parts=[types.Part(text=question)])
    answer: list[str] = []
    try:
        async for event in runner.run_async(
            user_id="me", session_id=session.id, new_message=message
        ):
            parts: list[Any] = list(event.content.parts or []) if event.content else []
            answer += [p.text for p in parts if p.text and not event.partial]
    finally:
        plugin.shutdown()  # flush the declared events before exiting
    return "".join(answer)


if __name__ == "__main__":
    print(asyncio.run(main(" ".join(sys.argv[1:]) or "What is the weather in Paris?")))
