# SPDX-License-Identifier: Apache-2.0
"""Record real LlamaIndex instrumentation payloads as test fixtures.

Runs LlamaIndex's OpenAI LLM (``llama-index-llms-openai``) and a
``FunctionAgent`` against the fake OpenAI provider of ``e2e/fake_openai.py``
on loopback, and writes what the dispatcher hands to event and span handlers
to ``tests/fixtures/<scenario>.json``: the LLM events, and the tool, step
and workflow spans. Content is made of markers (``PROMPT-MARK``...), keys and
model settings are left out, ids are kept as LlamaIndex made them.

Usage (from integrations/llamaindex)::

    uv run --no-sync python -m tests.capture
"""

from __future__ import annotations

import asyncio
import inspect
import json
import sys
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from typing import Any

from llama_index.core.agent.workflow import FunctionAgent
from llama_index.core.base.llms.base import BaseLLM
from llama_index.core.base.llms.types import ChatMessage
from llama_index.core.instrumentation import get_dispatcher  # type: ignore[attr-defined]
from llama_index.core.instrumentation.event_handlers import BaseEventHandler
from llama_index.core.instrumentation.events import BaseEvent
from llama_index.core.instrumentation.span import BaseSpan
from llama_index.core.instrumentation.span_handlers import BaseSpanHandler
from llama_index.core.tools import BaseTool, FunctionTool
from llama_index.core.workflow import Workflow

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e"))
from fake_openai import FAILING_MODEL, TOOL_NAME, serve

FIXTURES = Path(__file__).parent / "fixtures"
SYSTEM = "SYSTEM-MARK you review contracts"
PROMPT = "PROMPT-MARK is clause 7 enforceable"
ANSWER = "ANSWER-MARK clause 7 holds"
TOOL_ARG = "ARG-MARK clause-7"
TOOL_RESULT = "RESULT-MARK clause 7 text"
LLM_EVENTS = {
    "LLMChatStartEvent",
    "LLMChatInProgressEvent",
    "LLMChatEndEvent",
    "LLMCompletionStartEvent",
    "LLMCompletionInProgressEvent",
    "LLMCompletionEndEvent",
    "ExceptionEvent",
}
# Model settings LlamaIndex puts in `model_dict` (`to_dict()`): only these are
# kept in the fixtures; the rest holds the API key, base URL and headers.
MODEL_KEYS = ("model", "model_name", "class_name", "is_chat_model")


def _json(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


class Recorder(BaseEventHandler, BaseSpanHandler[BaseSpan]):
    """Event and span handler that writes down what LlamaIndex passes."""

    records: list[dict[str, Any]] = []  # noqa: RUF012 - a pydantic field

    @classmethod
    def class_name(cls) -> str:
        return "CaptureRecorder"

    def handle(self, event: BaseEvent, **kwargs: Any) -> None:
        name = event.class_name()
        if name not in LLM_EVENTS:
            return
        data: dict[str, Any] = {"class_name": name, "span_id": event.span_id}
        for field in type(event).model_fields:
            if field in ("timestamp", "id_", "span_id", "tags"):
                continue
            value = getattr(event, field)
            if field == "model_dict":
                value = {k: value[k] for k in MODEL_KEYS if k in value}
            elif field == "additional_kwargs":
                value = {k: v for k, v in value.items() if k != "tools"}
            elif field == "exception":
                value = type(value).__name__
            elif hasattr(value, "model_dump"):
                value = value.model_dump(mode="json")
            elif isinstance(value, list):
                value = [
                    v.model_dump(mode="json") if hasattr(v, "model_dump") else v for v in value
                ]
            data[field] = value
        data["tags"] = {k: v for k, v in event.tags.items() if k == "llamaindex.run_id"}
        self.records.append({"op": "event", **_json(data)})

    def span_enter(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        parent_id: str | None = None,
        tags: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        record: dict[str, Any] = {"op": "enter", "id": id_, "parent": parent_id}
        if isinstance(instance, BaseTool):
            record.update(kind="tool", tool=instance.metadata.name)
            record["arguments"] = _json(dict(bound_args.arguments))
        elif isinstance(instance, BaseLLM):
            record.update(kind="llm", module=type(instance).__module__)
            record["class"] = type(instance).__name__
        elif isinstance(instance, Workflow):
            record.update(kind="run", workflow=type(instance).__name__)
            record["name"] = getattr(instance, "name", None)
        elif instance is None and "ev" in bound_args.arguments:
            ev = bound_args.arguments["ev"]
            record.update(kind="step", event=type(ev).__name__)
            for key in ("current_agent_name", "tool_id", "tool_name"):
                if isinstance(getattr(ev, key, None), str):
                    record[key] = getattr(ev, key)
        else:
            return
        self.records.append(record)

    def span_exit(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        result: Any | None = None,
        **kwargs: Any,
    ) -> None:
        if isinstance(instance, BaseTool):
            self.records.append(
                {
                    "op": "exit",
                    "id": id_,
                    "result": {
                        "content": getattr(result, "content", None),
                        "is_error": getattr(result, "is_error", False),
                    },
                }
            )
        elif isinstance(instance, BaseLLM):
            self.records.append({"op": "exit", "id": id_})

    def span_drop(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        err: BaseException | None = None,
        **kwargs: Any,
    ) -> None:
        if isinstance(instance, (BaseTool, BaseLLM)):
            self.records.append({"op": "drop", "id": id_, "error": type(err).__name__})

    def new_span(self, *args: Any, **kwargs: Any) -> None:
        return None

    def prepare_to_exit_span(self, *args: Any, **kwargs: Any) -> None:
        return None

    def prepare_to_drop_span(self, *args: Any, **kwargs: Any) -> None:
        return None


def lookup_clause(clause: str) -> str:
    """Look up the text of a contract clause."""
    return TOOL_RESULT


def broken_lookup(clause: str) -> str:
    """Look up a clause (always fails)."""
    raise LookupError(f"no such clause {clause}")


def main() -> None:
    from llama_index.llms.openai import OpenAI

    _server, port = serve(ANSWER, TOOL_ARG)
    base = f"http://127.0.0.1:{port}/v1"

    def llm(model: str = "gpt-4o-mini") -> OpenAI:
        return OpenAI(model=model, api_base=base, api_key="not-a-real-key", max_retries=0)

    messages = [
        ChatMessage(role="system", content=SYSTEM),
        ChatMessage(role="user", content=PROMPT),
    ]
    recorder = Recorder()
    dispatcher = get_dispatcher()
    dispatcher.add_event_handler(recorder)
    dispatcher.add_span_handler(recorder)

    def agent(tool: Callable[..., str], stream: bool = False) -> FunctionAgent:
        fn = FunctionTool.from_defaults(tool, name=TOOL_NAME)
        return FunctionAgent(
            name="contract_agent",
            description="Reviews contracts.",
            tools=[fn],
            llm=llm(),
            system_prompt=SYSTEM,
            streaming=stream,
        )

    def run_agent(tool: Callable[..., str], stream: bool = False) -> Any:
        async def go() -> Any:
            return await agent(tool, stream).run(user_msg=PROMPT)

        return asyncio.run(go())

    def failing_chat() -> None:
        try:
            llm(FAILING_MODEL).chat(messages)
        except Exception as exc:
            print("expected:", type(exc).__name__)

    def failing_stream() -> None:
        try:
            for _ in llm(FAILING_MODEL).stream_chat(messages):
                pass
        except Exception as exc:
            print("expected:", type(exc).__name__)

    scenarios: dict[str, Callable[[], Any]] = {
        "chat": lambda: llm().chat(messages),
        "chat_stream": lambda: list(llm().stream_chat(messages)),
        "chat_error": failing_chat,
        "chat_stream_error": failing_stream,
        "completion": lambda: llm().complete(PROMPT),
        "agent_tool_call": lambda: run_agent(lookup_clause),
        "agent_tool_error": lambda: run_agent(broken_lookup),
        "agent_stream": lambda: run_agent(lookup_clause, True),
    }
    FIXTURES.mkdir(exist_ok=True)
    for name, run in scenarios.items():
        recorder.records = []
        run()
        out = {
            "scenario": name,
            "llama_index_core": version("llama-index-core"),
            "llama_index_llms_openai": version("llama-index-llms-openai"),
            "records": recorder.records,
        }
        text = json.dumps(out, indent=2, sort_keys=True) + "\n"
        assert "not-a-real-key" not in text
        (FIXTURES / f"{name}.json").write_text(text)
        print(f"{name}: {len(recorder.records)} records")


if __name__ == "__main__":
    main()
