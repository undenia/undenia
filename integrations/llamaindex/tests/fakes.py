# SPDX-License-Identifier: Apache-2.0
"""A scripted function-calling LLM for the tests: no network, no API key.

It goes through LlamaIndex's real ``llm_chat_callback`` / ``llm_completion_callback``
decorators and dispatcher spans, like every LlamaIndex LLM integration.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Generator, Sequence
from typing import Any

from llama_index.core.base.llms.types import (
    ChatMessage,
    ChatResponse,
    CompletionResponse,
    LLMMetadata,
)
from llama_index.core.llms.callbacks import llm_chat_callback, llm_completion_callback
from llama_index.core.llms.function_calling import FunctionCallingLLM
from llama_index.core.llms.llm import ToolSelection
from llama_index.core.tools import BaseTool
from pydantic import Field

# One step of a script: an answer, tool calls to make, or an error to raise.
Step = str | list[ToolSelection] | BaseException

USAGE = {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17}


def call(name: str, call_id: str = "call_1", **kwargs: Any) -> list[ToolSelection]:
    """A step that asks for one tool call."""
    return [ToolSelection(tool_id=call_id, tool_name=name, tool_kwargs=kwargs)]


class ScriptedLLM(FunctionCallingLLM):
    """Answers from its script, one step per chat call."""

    script: list[Any] = Field(default_factory=list)
    model: str = "scripted-model"
    fail_stream_after_first_chunk: bool = False
    calls: int = 0

    @classmethod
    def class_name(cls) -> str:
        return "ScriptedLLM"

    @property
    def metadata(self) -> LLMMetadata:
        return LLMMetadata(
            is_function_calling_model=True, is_chat_model=True, model_name=self.model
        )

    def _next(self) -> Step:
        self.calls += 1
        step: Step = self.script.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step

    def _response(self, step: Step) -> ChatResponse:
        if isinstance(step, list):
            message = ChatMessage(
                role="assistant", content="", additional_kwargs={"tool_calls": step}
            )
        else:
            message = ChatMessage(role="assistant", content=str(step))
        return ChatResponse(message=message, raw={"id": f"resp-{self.calls}", "usage": dict(USAGE)})

    def _chunks(self, step: Step) -> list[ChatResponse]:
        if isinstance(step, list):
            return [self._response(step)]
        text = str(step)
        middle = len(text) // 2
        out = []
        for prefix, delta in ((text[:middle], text[:middle]), (text, text[middle:])):
            out.append(
                ChatResponse(
                    message=ChatMessage(role="assistant", content=prefix),
                    delta=delta,
                    raw={"id": f"resp-{self.calls}", "usage": dict(USAGE)},
                )
            )
        return out

    @llm_chat_callback()
    def chat(self, messages: Sequence[ChatMessage], **kwargs: Any) -> ChatResponse:
        return self._response(self._next())

    @llm_chat_callback()
    async def achat(self, messages: Sequence[ChatMessage], **kwargs: Any) -> ChatResponse:
        return self._response(self._next())

    @llm_chat_callback()
    def stream_chat(
        self, messages: Sequence[ChatMessage], **kwargs: Any
    ) -> Generator[ChatResponse, None, None]:
        chunks = self._chunks(self._next())
        fail = self.fail_stream_after_first_chunk

        def gen() -> Generator[ChatResponse, None, None]:
            for i, chunk in enumerate(chunks):
                if fail and i == 1:
                    raise ConnectionError("stream cut")
                yield chunk

        return gen()

    @llm_chat_callback()
    async def astream_chat(
        self, messages: Sequence[ChatMessage], **kwargs: Any
    ) -> AsyncGenerator[ChatResponse, None]:
        chunks = self._chunks(self._next())

        async def gen() -> AsyncGenerator[ChatResponse, None]:
            for chunk in chunks:
                yield chunk

        return gen()

    @llm_completion_callback()
    def complete(self, prompt: str, formatted: bool = False, **kwargs: Any) -> CompletionResponse:
        return CompletionResponse(text=str(self._next()), raw={"id": f"cmpl-{self.calls}"})

    @llm_completion_callback()
    async def acomplete(
        self, prompt: str, formatted: bool = False, **kwargs: Any
    ) -> CompletionResponse:
        return CompletionResponse(text=str(self._next()), raw={"id": f"cmpl-{self.calls}"})

    @llm_completion_callback()
    def stream_complete(
        self, prompt: str, formatted: bool = False, **kwargs: Any
    ) -> Generator[CompletionResponse, None, None]:
        text = str(self._next())

        def gen() -> Generator[CompletionResponse, None, None]:
            yield CompletionResponse(text=text[:3], delta=text[:3])
            yield CompletionResponse(text=text, delta=text[3:])

        return gen()

    @llm_completion_callback()
    async def astream_complete(
        self, prompt: str, formatted: bool = False, **kwargs: Any
    ) -> AsyncGenerator[CompletionResponse, None]:
        text = str(self._next())

        async def gen() -> AsyncGenerator[CompletionResponse, None]:
            yield CompletionResponse(text=text, delta=text)

        return gen()

    def _prepare_chat_with_tools(
        self,
        tools: Sequence[BaseTool],
        user_msg: str | ChatMessage | None = None,
        chat_history: list[ChatMessage] | None = None,
        verbose: bool = False,
        allow_parallel_tool_calls: bool = False,
        tool_required: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        messages = list(chat_history or [])
        if user_msg is not None:
            messages.append(
                ChatMessage(role="user", content=user_msg)
                if isinstance(user_msg, str)
                else user_msg
            )
        return {"messages": messages, "tools": tools}

    def get_tool_calls_from_response(
        self, response: ChatResponse, error_on_no_tool_call: bool = False, **kwargs: Any
    ) -> list[ToolSelection]:
        calls: list[ToolSelection] = response.message.additional_kwargs.get("tool_calls", [])
        return calls


class DelegatingLLM(ScriptedLLM):
    """``achat`` calls ``chat`` on itself, as ``CustomLLM`` and many wrappers do."""

    @classmethod
    def class_name(cls) -> str:
        return "DelegatingLLM"

    @llm_chat_callback()
    async def achat(self, messages: Sequence[ChatMessage], **kwargs: Any) -> ChatResponse:
        response: ChatResponse = self.chat(messages, **kwargs)
        return response


class LazyDelegatingLLM(ScriptedLLM):
    """``astream_chat`` calls ``stream_chat`` from its generator, as ``CustomLLM`` does.

    The inner call starts after the outer call's span has exited.
    """

    @classmethod
    def class_name(cls) -> str:
        return "LazyDelegatingLLM"

    @llm_chat_callback()
    async def astream_chat(
        self, messages: Sequence[ChatMessage], **kwargs: Any
    ) -> AsyncGenerator[ChatResponse, None]:
        async def gen() -> AsyncGenerator[ChatResponse, None]:
            for chunk in self.stream_chat(messages, **kwargs):
                yield chunk

        return gen()
