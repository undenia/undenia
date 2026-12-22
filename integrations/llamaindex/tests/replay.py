# SPDX-License-Identifier: Apache-2.0
"""Replay a recorded fixture (``tests/capture.py``) through a recorder, LlamaIndex not running."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from llama_index.core.agent.workflow import FunctionAgent
from llama_index.core.instrumentation.events import exception as exception_events
from llama_index.core.instrumentation.events import llm as llm_events
from llama_index.core.tools import FunctionTool, ToolOutput
from pydantic import ValidationError

from undenia_llamaindex import UndeniaRecorder

from .fakes import ScriptedLLM

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text())
    return data


def error_of(name: str) -> BaseException:
    """An exception of the recorded class name."""
    return cast(BaseException, type(name, (Exception,), {})())


def _without_tool_call_blocks(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _without_tool_call_blocks(v) for k, v in value.items()}
    if isinstance(value, list):
        return [
            _without_tool_call_blocks(v)
            for v in value
            if not (isinstance(v, dict) and v.get("block_type") == "tool_call")
        ]
    return value


def event_of(record: dict[str, Any]) -> Any:
    """The LlamaIndex event a fixture record describes."""
    data = {k: v for k, v in record.items() if k != "op"}
    name = data.pop("class_name")
    cls = getattr(llm_events, name, None) or getattr(exception_events, name)
    if name == "ExceptionEvent":
        data["exception"] = error_of(data["exception"])
    try:
        return cls.model_validate(data)
    except ValidationError:
        # LlamaIndex before 0.14 has no ToolCallBlock: its messages keep tool
        # calls in `additional_kwargs` only, which the fixtures also hold.
        return cls.model_validate(_without_tool_call_blocks(data))


def _llm(record: dict[str, Any]) -> Any:
    cls = type(record["class"], (ScriptedLLM,), {"__module__": record["module"]})
    return cls(script=[])


def _tool(record: dict[str, Any]) -> FunctionTool:
    def fn(**kwargs: Any) -> str:
        return ""

    return FunctionTool.from_defaults(fn, name=record["tool"], description="replayed")


def replay(recorder: UndeniaRecorder, records: list[dict[str, Any]]) -> None:
    """Hand the recorded events and spans to the recorder, in their order."""
    instances: dict[str, Any] = {}
    for record in records:
        op = record["op"]
        if op == "event":
            recorder.event_handler.handle(event_of(record))
            continue
        span_id = record["id"]
        if op == "enter":
            kind = record["kind"]
            arguments: dict[str, Any] = {}
            instance: Any = None
            if kind == "llm":
                instance = _llm(record)
            elif kind == "tool":
                instance = _tool(record)
                arguments = record["arguments"]
            elif kind == "run":
                instance = FunctionAgent(
                    name=record["name"] or "Agent", llm=ScriptedLLM(script=[]), tools=[]
                )
            else:
                arguments = {
                    "ev": SimpleNamespace(
                        current_agent_name=record.get("current_agent_name"),
                        tool_id=record.get("tool_id"),
                    )
                }
            instances[span_id] = instance
            recorder.span_handler.span_enter(
                id_=span_id,
                bound_args=cast(Any, SimpleNamespace(arguments=arguments)),
                instance=instance,
                parent_id=record["parent"],
                tags={},
            )
        elif op == "exit":
            result: Any = None
            if "result" in record:
                result = ToolOutput(
                    content=record["result"]["content"] or "",
                    tool_name="replayed",
                    raw_input={},
                    raw_output=record["result"]["content"],
                    is_error=record["result"]["is_error"],
                )
            recorder.span_handler.span_exit(
                id_=span_id,
                bound_args=cast(Any, None),
                instance=instances.get(span_id),
                result=result,
            )
        elif op == "drop":
            recorder.span_handler.span_drop(
                id_=span_id,
                bound_args=cast(Any, None),
                instance=instances.get(span_id),
                err=error_of(record["error"]),
            )
