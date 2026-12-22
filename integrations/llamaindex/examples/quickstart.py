# SPDX-License-Identifier: Apache-2.0
"""A LlamaIndex agent recorded by Undenia, runnable without any API key.

    pip install llama-index-instrumentation-undenia
    export UNDENIA_ENDPOINT=unix:///run/undenia/sdk.sock   # or https://gateway.example.com
    python quickstart.py

The LLM is a scripted offline model, so the script runs anywhere: swap it for
``OpenAI(model=...)``, ``Anthropic(model=...)``... and nothing else changes.
Each LLM call becomes an ``llm.request`` / ``llm.response`` pair and the tool
call an ``mcp.call`` / ``mcp.result`` pair in the Undenia chain, with only
hashes of the messages, arguments and results.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import Any

from llama_index.core.agent.workflow import ReActAgent
from llama_index.core.base.llms.types import CompletionResponse, LLMMetadata
from llama_index.core.llms import CustomLLM
from llama_index.core.llms.callbacks import llm_completion_callback
from llama_index.core.tools import FunctionTool
from pydantic import Field

import undenia_llamaindex


def get_clause(number: str) -> str:
    """Return the text of a contract clause."""
    return f"Clause {number}: either party may terminate with 30 days notice."


class OfflineLLM(CustomLLM):
    """Answers from a script (a stand-in for a real model)."""

    replies: list[str] = Field(default_factory=list)

    @property
    def metadata(self) -> LLMMetadata:
        return LLMMetadata(model_name="offline-demo")

    @llm_completion_callback()
    def complete(self, prompt: str, formatted: bool = False, **kwargs: Any) -> CompletionResponse:
        return CompletionResponse(text=self.replies.pop(0))

    @llm_completion_callback()
    def stream_complete(
        self, prompt: str, formatted: bool = False, **kwargs: Any
    ) -> Generator[CompletionResponse, None, None]:
        text = self.replies.pop(0)
        yield CompletionResponse(text=text, delta=text)


async def ask() -> str:
    llm = OfflineLLM(
        replies=[
            'Thought: I need clause 12.\nAction: get_clause\nAction Input: {"number": "12"}',
            "Thought: I can answer.\nAnswer: Clause 12 allows termination with 30 days notice.",
        ]
    )
    agent = ReActAgent(
        name="contract_review",
        tools=[FunctionTool.from_defaults(get_clause)],
        llm=llm,
        streaming=False,
    )
    return str(await agent.run(user_msg="Can we terminate the contract early?"))


def main() -> int:
    # One line: every LLM and tool call of the process is declared to Undenia
    # (endpoint and token from UNDENIA_ENDPOINT / UNDENIA_TOKEN).
    recorder = undenia_llamaindex.enable()
    print(asyncio.run(ask()))
    recorder.flush()
    stats = recorder.stats
    print(
        f"declared: {stats.llm_calls} LLM calls, {stats.tool_calls} tool calls; "
        f"sent {stats.sent}, dropped {stats.dropped_queue_full + stats.dropped_after_retries}"
    )
    return 0 if stats.sent == stats.queued and stats.errors == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
