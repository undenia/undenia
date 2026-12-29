# SPDX-License-Identifier: Apache-2.0
"""A Haystack agent whose model calls and tool calls are recorded by Undenia.

pip install undenia-haystack
export OPENAI_API_KEY=...
export UNDENIA_ENDPOINT=https://gateway.example.com   # or the local sensor
export UNDENIA_TOKEN=...                              # gateway only
python quickstart.py
"""

from typing import Annotated

from haystack import Pipeline
from haystack.components.agents import Agent
from haystack.components.generators.chat import OpenAIChatGenerator
from haystack.dataclasses import ChatMessage
from haystack.tools import tool

import undenia_haystack


@tool
def opening_hours(city: Annotated[str, "Name of the city"]) -> str:
    """Opening hours of our office in a city."""
    return f"{city}: 9:00 to 17:00"


def main() -> None:
    tracer = undenia_haystack.enable()

    # The pipeline's name is the agent recorded by Undenia.
    pipeline = Pipeline(metadata={"name": "travel-desk"})
    pipeline.add_component(
        "agent",
        Agent(chat_generator=OpenAIChatGenerator(model="gpt-5-mini"), tools=[opening_hours]),
    )
    question = ChatMessage.from_user("When does the Lyon office open?")
    result = pipeline.run({"agent": {"messages": [question]}})
    print(result["agent"]["last_message"].text)

    tracer.close()  # send what is still queued before the process ends


if __name__ == "__main__":
    main()
