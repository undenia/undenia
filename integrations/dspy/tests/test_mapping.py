# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import datetime as dt
import enum
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import dspy
import pytest

from dspy_undenia import CallRecord, content_hash, llm_events, tool_events
from dspy_undenia._mapping import api_host, cut, request_body, to_jsonable


class Colour(enum.Enum):
    RED = "red"


@dataclass
class Point:
    x: int


class Broken:
    def model_dump(self) -> dict[str, Any]:
        raise RuntimeError("no")


class Pydanticish:
    def model_dump(self) -> dict[str, Any]:
        return {"a": 1}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (True, True),
        (2**60, str(2**60)),
        (float("nan"), "nan"),
        ("a\ud800b", "a?b"),
        ({1: (1, 2)}, {"1": [1, 2]}),
        ({"b", "a"}, ["a", "b"]),
        (Colour.RED, "red"),
        (Point(3), {"x": 3}),
        (Pydanticish(), {"a": 1}),
        (dt.date(2026, 1, 2), "2026-01-02"),
        (Broken(), "<tests.test_mapping.Broken>"),
        (int, "<builtins.int>"),
        (dspy.Example(question="q", n=1), {"question": "q", "n": 1}),
        (dspy.Prediction(answer="a"), {"answer": "a"}),
    ],
)
def test_to_jsonable(value: Any, expected: Any) -> None:
    assert to_jsonable(value) == expected
    assert content_hash(value)


def test_deep_and_circular_content() -> None:
    deep: Any = "x"
    for _ in range(100):
        deep = [deep]
    loop: list[Any] = []
    loop.append(loop)
    assert content_hash(deep)
    assert content_hash(loop)


def test_connection_settings_are_not_hashed() -> None:
    inputs = {
        "prompt": "hi",
        "messages": None,
        "kwargs": {"api_key": "sk", "temperature": 0, "stop": None},
        "options": {"api_key": "sk"},
        "api_base": "https://x",
    }
    assert request_body(inputs) == {"prompt": "hi", "kwargs": {"temperature": 0}}


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://u:p@llm.example.com:8443/v1?k=1", "llm.example.com:8443"),
        ("llm.example.com/v1", "llm.example.com"),
        ("http://[bad", None),
        ("http:///x", None),
        ("", None),
        (None, None),
    ],
)
def test_api_host(url: Any, host: str | None) -> None:
    assert api_host(url) == host


def lm_record(model: Any, outputs: Any = None, **attributes: Any) -> CallRecord:
    return CallRecord("1", instance=SimpleNamespace(model=model, **attributes), outputs=outputs)


@pytest.mark.parametrize(
    ("model", "kwargs", "provider", "name"),
    [
        ("openai/gpt-5-mini", {}, "openai", "gpt-5-mini"),
        ("openai/gpt-5-mini", {"api_base": "https://api.openai.com/v1"}, "openai", "gpt-5-mini"),
        ("openai/qwen", {"api_base": "http://localhost:8000/v1"}, "openai-compatible", "qwen"),
        ("anthropic/claude-sonnet-5-6", {}, "anthropic", "claude-sonnet-5-6"),
        ("openrouter/mistral/large", {}, "openrouter", "mistral/large"),
        ("custom", {}, "unknown", "custom"),
        (None, {}, "unknown", "unknown"),
    ],
)
def test_provider(model: Any, kwargs: Any, provider: str, name: str) -> None:
    request, _ = llm_events(lm_record(model, ["x"], kwargs=kwargs))
    assert (request.data["provider"], request.data["model"]) == (provider, name)


def test_response_object() -> None:
    usage = SimpleNamespace(input_tokens=3, output_tokens=float("inf"))
    response = SimpleNamespace(model="m-2", usage=usage, finish_reason="stop", cache_hit=False)
    _, event = llm_events(lm_record("openai/m", response), dspy_version="3.5.1")
    assert event.data["model"] == "m-2"
    assert event.data["requested_model"] == "m"
    assert (event.data["tokens_in"], event.data["tokens_out"]) == (3, 0)
    assert event.data["finish_reason"] == "stop"
    assert event.data["via"] == {"name": "dspy", "version": "3.5.1"}


def test_history_of_another_call_is_not_used() -> None:
    other = {"outputs": ["x"], "usage": {"prompt_tokens": 99}, "response_model": "other"}
    request, response = llm_events(lm_record("openai/m", ["x"], history=[None, other]))
    assert response.data["model"] == "m"
    assert request.data["tokens_in"] == 0
    assert "cached" not in response.data


def test_odd_finish_reason_is_dropped() -> None:
    response = SimpleNamespace(choices=[SimpleNamespace(finish_reason="not a reason")])
    outputs = ["x"]
    history = [{"outputs": outputs, "response": [response], "usage": {"prompt_tokens": True}}]
    _, event = llm_events(lm_record("openai/m", outputs, history=history))
    assert "finish_reason" not in event.data
    assert event.data["tokens_in"] == 0


def test_mcp_tool_has_no_known_server() -> None:
    def func() -> None: ...

    func.__module__ = "dspy.utils.mcp"
    tool = SimpleNamespace(name="search", func=func)
    call, _ = tool_events(CallRecord("1", instance=tool, inputs={"kwargs": {}}))
    assert call.data["server"] == "mcp:unknown"


def test_tool_called_from_code() -> None:
    def args_hash(args: list[Any], kwargs: dict[str, Any]) -> str:
        inputs = {"tool_name": "lookup", "args": args, "kwargs": kwargs}
        call, _ = tool_events(CallRecord("1", instance=object(), inputs=inputs))
        assert call.data["tool"] == "lookup"
        return str(call.data["args_sha256"])

    assert args_hash([], {"q": 1}) == content_hash({"q": 1})
    assert args_hash([1], {}) == content_hash({"args": [1], "kwargs": {}})


def test_cut() -> None:
    assert cut("é" * 10, 5) == "éé"
