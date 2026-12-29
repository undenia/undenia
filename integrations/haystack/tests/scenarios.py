# SPDX-License-Identifier: Apache-2.0
"""The Haystack pipelines and agents that the tests, the fixtures and the e2e script run."""

from __future__ import annotations

from typing import Any

from haystack import Pipeline
from haystack.components.agents import Agent
from haystack.components.builders import ChatPromptBuilder
from haystack.components.generators.chat import OpenAIChatGenerator
from haystack.dataclasses import ChatMessage
from haystack.tools import Tool
from haystack.utils import Secret

from .fake_openai import FAKE_KEY

PROMPT_TEXT = "PROMPT-MARK-2290 plan the review of robert"
SYSTEM_TEXT = "SYSTEM-MARK-4471 you are the payroll desk"
RESULT_TEXT = "RESULT-MARK-6157 robert earns plenty"
TOOL_ERROR_TEXT = "FAILURE-MARK-9034 robert is not in the database"
PIPELINE = "payroll-review"

PARAMETERS = {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}
RAN: list[str] = []


def _lookup(query: str) -> str:
    RAN.append(query)
    return RESULT_TEXT


def _broken(query: str) -> str:
    RAN.append(query)
    raise ValueError(TOOL_ERROR_TEXT)


def lookup_tool() -> Tool:
    return Tool("lookup", "Look up payroll data.", PARAMETERS, _lookup)


def broken_tool() -> Tool:
    return Tool("broken", "Always fails.", PARAMETERS, _broken)


def generator(url: str, *, model: str = "fake-model", streaming: bool = False) -> Any:
    return OpenAIChatGenerator(
        api_key=Secret.from_token(FAKE_KEY),
        model=model,
        api_base_url=url,
        max_retries=0,
        streaming_callback=(lambda _chunk: None) if streaming else None,
    )


def rag_pipeline(url: str, *, name: str | None = PIPELINE, **options: Any) -> Pipeline:
    pipeline = Pipeline(metadata={"name": name} if name else {})
    template = [ChatMessage.from_system(SYSTEM_TEXT), ChatMessage.from_user("{{ question }}")]
    pipeline.add_component(
        "prompt", ChatPromptBuilder(template=template, required_variables=["question"])
    )
    pipeline.add_component("llm", generator(url, **options))
    pipeline.connect("prompt.prompt", "llm.messages")
    return pipeline


def ask(pipeline: Pipeline) -> str:
    result = pipeline.run({"prompt": {"question": PROMPT_TEXT}})
    return str(result["llm"]["replies"][0].text)


def agent(url: str, *tools: Tool, **options: Any) -> Agent:
    return Agent(
        chat_generator=generator(url),
        tools=list(tools or (lookup_tool(),)),
        system_prompt=SYSTEM_TEXT,
        **options,
    )


def agent_pipeline(url: str, *tools: Tool, name: str | None = None) -> Pipeline:
    pipeline = Pipeline(metadata={"name": name} if name else {})
    pipeline.add_component("desk", agent(url, *tools))
    return pipeline


def ask_agent(pipeline: Pipeline) -> str:
    result = pipeline.run({"desk": {"messages": [ChatMessage.from_user(PROMPT_TEXT)]}})
    return str(result["desk"]["last_message"].text)
