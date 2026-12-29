# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import datetime as dt
import enum
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from haystack.dataclasses import ChatMessage, Document, ToolCall
from haystack.tools import Toolset

from undenia_haystack import (
    SpanRecord,
    ToolIdentity,
    approval_event,
    content_hash,
    llm_events,
    tool_events,
    tool_identity,
)
from undenia_haystack._mapping import cut, provider_of, request_body, span_kind, to_jsonable

from .scenarios import lookup_tool

STRATEGY = "haystack.agent.hook.human_in_the_loop.strategy"


class Colour(enum.Enum):
    RED = "red"


@dataclass
class Point:
    x: int


class Broken:
    def to_dict(self) -> dict[str, Any]:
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
    ],
)
def test_to_jsonable(value: Any, expected: Any) -> None:
    assert to_jsonable(value) == expected
    assert content_hash(value)


def test_haystack_objects_have_a_stable_form() -> None:
    message = ChatMessage.from_user("hello")
    assert to_jsonable(message) == message.to_dict()
    assert to_jsonable(Document(content="x", id="1"))["content"] == "x"
    spec = to_jsonable(lookup_tool())
    assert spec == to_jsonable(Toolset([lookup_tool()]))[0]
    assert spec["name"] == "lookup"
    assert "function" not in spec
    # No memory address, so the same content always has the same hash.
    assert content_hash({"a": object()}) == content_hash({"a": object()})


def test_nesting_is_bounded() -> None:
    value: Any = "x"
    for _ in range(200):
        value = [value]
    assert content_hash(value)


def test_request_body_leaves_callbacks_out() -> None:
    inputs = {"messages": [], "streaming_callback": print, "on_x": lambda: 0, "tools": None}
    assert request_body(inputs) == {"messages": []}


def test_cut_keeps_whole_characters() -> None:
    assert cut("é" * 10, 5) == "éé"


@pytest.mark.parametrize(
    ("inputs", "outputs", "kind"),
    [
        (["messages"], ["replies"], "llm"),
        (["prompt"], ["replies", "meta"], "llm"),
        (["prompt"], ["images"], "llm"),
        (["messages"], ["tool_messages", "state"], "tool_invoker"),
        (["replies"], ["answers"], None),
        (["query"], ["documents"], None),
    ],
)
def test_span_kind(inputs: list[str], outputs: list[str], kind: str | None) -> None:
    tags = {
        "haystack.component.input_spec": dict.fromkeys(inputs),
        "haystack.component.output_spec": dict.fromkeys(outputs),
    }
    assert span_kind("haystack.component.run", tags) == kind
    assert span_kind("haystack.pipeline.run", tags) is None


def test_older_generators() -> None:
    """Generators that answer strings, with the metadata next to them."""
    record = SpanRecord(
        operation="haystack.component.run",
        tags={
            "haystack.component.type": "HuggingFaceAPIGenerator",
            "haystack.component.input_spec": {"prompt": None},
            "haystack.component.output_spec": {"replies": None, "meta": None},
        },
        input={"prompt": "hi"},
        has_input=True,
        output={
            "replies": ["yo"],
            "meta": [{"model": "m", "usage": {"input_tokens": 3, "output_tokens": 4.0}}],
        },
        has_output=True,
    )
    request, response = llm_events(record)
    assert request.data["api"] == "completions"
    assert response.data["provider"] == "huggingface"
    assert (response.data["model"], response.data["tokens_in"]) == ("m", 3)
    assert response.data["tokens_out"] == 4


def test_images_and_missing_output() -> None:
    tags = {
        "haystack.component.type": "OpenAIImageGenerator",
        "haystack.component.input_spec": {"prompt": None},
        "haystack.component.output_spec": {"images": None},
    }
    _, response = llm_events(SpanRecord("haystack.component.run", tags))
    assert response.data["api"] == "images"
    assert response.data["response_missing"] is True


@pytest.mark.parametrize(
    ("component", "provider"),
    [
        ("AzureOpenAIChatGenerator", "azure-openai"),
        ("OpenAIResponsesChatGenerator", "openai"),
        ("AnthropicChatGenerator", "anthropic"),
        ("MyGenerator", "unknown"),
        (None, "unknown"),
    ],
)
def test_provider(component: str | None, provider: str) -> None:
    assert provider_of(component) == provider


@pytest.mark.parametrize(
    ("info", "server"),
    [
        ({"url": "https://user:secret@mcp.example.com:8443/p?token=x"}, "mcp:mcp.example.com:8443"),
        ({"base_url": "http://localhost"}, "mcp:localhost"),
        ({"command": "/home/robert/bin/server", "args": ["--key", "x"]}, "mcp:stdio:server"),
        ({"command": "C:\\Users\\robert\\server.exe"}, "mcp:stdio:server.exe"),
        ({"url": "http://[bad"}, "mcp:unknown"),
        ({"url": "http://"}, "mcp:unknown"),
        ({}, "mcp:unknown"),
    ],
)
def test_mcp_tools(info: dict[str, Any], server: str) -> None:
    assert tool_identity(SimpleNamespace(_server_info=SimpleNamespace(**info))).server == server


def test_local_tools() -> None:
    assert tool_identity(lookup_tool()) == ToolIdentity("haystack:local", "Tool")
    assert tool_identity(None) == ToolIdentity("haystack:local", None)


def test_real_mcp_tool_attribute() -> None:
    """``_server_info`` is what ``mcp-haystack`` calls it; checked when it is installed."""
    module = pytest.importorskip("haystack_integrations.tools.mcp.mcp_tool")
    assert "self._server_info = " in Path(module.__file__).read_text()


def test_tool_invoker_that_raises() -> None:
    call = ToolCall("lookup", {"query": "x"}, id="1")
    record = SpanRecord(
        operation="haystack.component.run",
        span_id="s",
        tags={
            "haystack.component.input_spec": {"messages": None},
            "haystack.component.output_spec": {"tool_messages": None},
        },
        input={"messages": [ChatMessage.from_assistant(tool_calls=[call, call])]},
        has_input=True,
        error=ValueError("robert"),
    )
    events = tool_events(record)
    assert [e.kind for e in events] == ["mcp.call", "mcp.result"] * 2
    assert [e.data["call_id"] for e in events] == ["s-0", "s-0", "s-1", "s-1"]
    assert {e.data["error"] for e in events if e.kind == "mcp.result"} == {"ValueError"}


def test_tool_error_output_is_told_from_a_tool_that_returns_an_error_member() -> None:
    def status(output: Any) -> str:
        record = SpanRecord("haystack.agent.step.tool", output=output, has_output=True)
        return str(tool_events(record)[1].data["status"])

    assert status({"error": "Failed to invoke Tool `x` with parameters {}. Error: y"}) == "error"
    assert status({"error": "no such city"}) == "ok"


@pytest.mark.parametrize(
    ("decision", "expected"),
    [("confirm", "approved"), ("modify", "approved"), ("reject", "denied"), (None, None)],
)
def test_approvals(decision: str | None, expected: str | None) -> None:
    record = SpanRecord(
        operation=STRATEGY,
        span_id="s",
        tags={
            f"{STRATEGY}.type": "haystack.hooks.BlockingConfirmationStrategy",
            f"{STRATEGY}.decision": decision,
            "haystack.tool.name": "pay",
        },
        input={"tool_params": {"amount": 10}},
        output={"final_tool_params": {"amount": 5}},
    )
    event = approval_event(record)
    if expected is None:
        assert event is None
        return
    assert event is not None
    assert event.kind == "approval.decided"
    assert event.data["decision"] == expected
    assert event.data["approver"] == "strategy:BlockingConfirmationStrategy"
    assert event.data["args_sha256"] == content_hash({"amount": 10})
    modified = event.data.get("approved_args_sha256")
    assert modified == (content_hash({"amount": 5}) if decision == "modify" else None)
