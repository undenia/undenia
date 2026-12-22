# SPDX-License-Identifier: Apache-2.0
"""The pure mapping, on payloads recorded from LlamaIndex (``tests/capture.py``)."""

from __future__ import annotations

import json
import math
from types import SimpleNamespace
from typing import Any

import pytest
from llama_index.core.base.llms.types import (
    ChatMessage,
    ChatResponse,
    CompletionResponse,
    ImageBlock,
    TextBlock,
)
from llama_index.core.llms.llm import ToolSelection
from llama_index.core.tools import ToolOutput
from undenia.client import content_sha256

from undenia_llamaindex import UndeniaRecorder, _mapping
from undenia_llamaindex._mapping import (
    AgentContext,
    call_extra,
    completion_response_body,
    cut,
    error_name,
    hash_value,
    llm_model,
    llm_provider,
    message_view,
    request_body,
    resolve_agent,
    response_body,
    response_id,
    span_method,
    to_jsonable,
    token_usage,
    tool_args,
    tool_result,
)

from .conftest import MemoryTransport, events_of, kinds
from .replay import event_of, load, replay

SYSTEM = "SYSTEM-MARK you review contracts"
PROMPT = "PROMPT-MARK is clause 7 enforceable"
ANSWER = "ANSWER-MARK clause 7 holds"
TOOL_ARG = "ARG-MARK clause-7"
TOOL_RESULT = "RESULT-MARK clause 7 text"
SCENARIOS = (
    "chat",
    "chat_stream",
    "chat_error",
    "chat_stream_error",
    "completion",
    "agent_tool_call",
    "agent_tool_error",
    "agent_stream",
)


def first_event(name: str, class_name: str) -> Any:
    for record in load(name)["records"]:
        if record["op"] == "event" and record["class_name"] == class_name:
            return event_of(record)
    raise AssertionError(f"no {class_name} in {name}")


def last_event(name: str, class_name: str) -> Any:
    found = None
    for record in load(name)["records"]:
        if record["op"] == "event" and record["class_name"] == class_name:
            found = event_of(record)
    assert found is not None
    return found


# -- messages and bodies ------------------------------------------------------------


def test_message_view_of_recorded_messages() -> None:
    start = first_event("chat", "LLMChatStartEvent")
    assert request_body(messages=start.messages) == [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": PROMPT},
    ]


def test_recorded_dicts_and_objects_hash_the_same() -> None:
    record = next(r for r in load("chat")["records"] if r.get("class_name") == "LLMChatStartEvent")
    as_dicts = request_body(messages=record["messages"])
    as_objects = request_body(messages=event_of(record).messages)
    assert hash_value(as_dicts) == hash_value(as_objects)


def test_streamed_and_plain_answers_hash_the_same() -> None:
    plain = response_body(last_event("chat", "LLMChatEndEvent").response)
    streamed = response_body(last_event("chat_stream", "LLMChatEndEvent").response)
    assert plain == {"role": "assistant", "content": ANSWER}
    assert hash_value(plain) == hash_value(streamed)


def test_tool_call_message_views() -> None:
    plain = response_body(first_event("agent_tool_call", "LLMChatEndEvent").response)
    streamed = response_body(first_event("agent_stream", "LLMChatEndEvent").response)
    for view in (plain, streamed):
        assert isinstance(view, dict)
        [call] = view["tool_calls"]
        assert call["name"] == "lookup_clause"
        assert json.loads(call["args"]) == {"clause": TOOL_ARG}
        assert call["id"].startswith("call_e2e_")
    second = first_event_after_tool("agent_tool_call")
    views = request_body(messages=second.messages)
    assert isinstance(views, list)
    assert views[-1]["role"] == "tool"
    assert views[-1]["content"] == TOOL_RESULT
    assert views[-1]["tool_call_id"].startswith("call_e2e_")


def first_event_after_tool(name: str) -> Any:
    starts = [
        event_of(r)
        for r in load(name)["records"]
        if r["op"] == "event" and r["class_name"] == "LLMChatStartEvent"
    ]
    assert len(starts) == 2
    return starts[1]


def test_message_view_shapes() -> None:
    image = ChatMessage(
        role="user",
        blocks=[
            TextBlock(text="a"),
            TextBlock(text="b"),
            ImageBlock(url="https://example.test/i.png"),
        ],
    )
    view = message_view(image)
    assert view["role"] == "user"
    assert view["content"] == ["a", "b"]
    assert view["blocks"][0]["block_type"] == "image"
    empty = message_view(ChatMessage(role="assistant", content=None))
    assert empty == {"role": "assistant", "content": None}
    selections = ChatMessage(
        role="assistant",
        content="",
        additional_kwargs={
            "tool_calls": [ToolSelection(tool_id="t1", tool_name="f", tool_kwargs={"x": 1})],
            "name": "bot",
            "prompt_tokens": 3,
        },
    )
    view = message_view(selections)
    assert view["tool_calls"] == [{"id": "t1", "name": "f", "args": {"x": 1}}]
    assert view["name"] == "bot"
    assert "prompt_tokens" not in json.dumps(view)
    block_call = SimpleNamespace(
        block_type="tool_call", tool_call_id="t2", tool_name="g", tool_kwargs={}
    )
    assert message_view(SimpleNamespace(role="assistant", blocks=[block_call]))["tool_calls"] == [
        {"id": "t2", "name": "g", "args": {}}
    ]
    odd = message_view(
        {"role": "user", "content": {"rich": True}, "additional_kwargs": {"tool_calls": [{"x": 1}]}}
    )
    assert odd["content"] is None
    assert odd["blocks"] == [{"rich": True}]
    assert odd["tool_calls"] == [{"id": None, "name": None, "args": {"x": 1}}]
    assert message_view({"content": "hi"}) == {"role": "unknown", "content": "hi"}
    assert (
        message_view({"role": "user", "blocks": [{"block_type": "text", "text": 5}]})["content"]
        == "5"
    )


def test_bodies_without_content() -> None:
    assert request_body() is None
    assert request_body(prompt=PROMPT) == PROMPT
    assert response_body(None) is None
    assert response_body(ChatResponse(message=ChatMessage(role="assistant", content="x"))) == {
        "role": "assistant",
        "content": "x",
    }
    assert completion_response_body(CompletionResponse(text="t")) == "t"
    assert completion_response_body(None) is None
    assert hash_value(None) == content_sha256(b"")
    assert hash_value("x") == content_sha256("x")


def test_to_jsonable() -> None:
    class Odd:
        def model_dump(self, mode: str) -> Any:
            raise RuntimeError("no")

        def __str__(self) -> str:
            return "odd"

    deep: Any = "x"
    for _ in range(40):
        deep = [deep]
    out = to_jsonable({"b": b"\x00", "t": (1, 2.5), "odd": Odd(), "deep": deep, 3: None})
    assert out["b"] == content_sha256(b"\x00")
    assert out["t"] == [1, 2.5]
    assert out["odd"] == "odd"
    assert out["3"] is None
    assert "<nested too deeply>" in json.dumps(out["deep"])
    assert to_jsonable(ChatMessage(role="user", content="q")) == {"role": "user", "content": "q"}
    assert (
        to_jsonable(ToolSelection(tool_id="a", tool_name="b", tool_kwargs={}))["tool_name"] == "b"
    )


# -- usage, ids, provider, model --------------------------------------------------------


def test_usage_and_response_id_from_recorded_responses() -> None:
    plain = last_event("chat", "LLMChatEndEvent").response
    assert token_usage(plain) == (11, 3)
    assert response_id(plain) == "chatcmpl-e2e-1"
    streamed = last_event("chat_stream", "LLMChatEndEvent").response
    assert token_usage(streamed) == (11, 3)
    assert response_id(streamed) is not None
    completion = last_event("completion", "LLMCompletionEndEvent").response
    assert token_usage(completion) == (11, 3)


def test_usage_shapes() -> None:
    assert token_usage(None) == (0, 0)
    assert token_usage(SimpleNamespace(raw={"usage": {"input_tokens": 4, "output_tokens": 2}})) == (
        4,
        2,
    )
    assert token_usage(SimpleNamespace(raw=None, additional_kwargs={"prompt_tokens": 7})) == (7, 0)
    assert token_usage(
        SimpleNamespace(raw={"usage_metadata": {"input_tokens": 1, "output_tokens": 9}})
    ) == (1, 9)
    assert token_usage(
        SimpleNamespace(raw={"usage": {"prompt_tokens": -3, "completion_tokens": True}})
    ) == (0, 0)
    assert token_usage(
        SimpleNamespace(raw={"usage": {"prompt_tokens": 2.7, "completion_tokens": math.inf}})
    ) == (2, 0)
    assert token_usage(SimpleNamespace(raw={"usage": {"total_tokens": 3}})) == (0, 0)
    assert response_id(SimpleNamespace(raw={"id": "  "})) is None
    assert response_id(SimpleNamespace(raw={"id": "x" * 400})) == "x" * 256


def test_provider_and_model() -> None:
    start = first_event("chat", "LLMChatStartEvent")
    assert llm_provider("llama_index.llms.openai.base", "OpenAI", start.model_dict) == "openai"
    assert llm_model(start.model_dict) == "gpt-4o-mini"
    assert llm_provider("my.module", "MyLLM", {}) == "MyLLM"
    assert llm_provider(None, None, {"class_name": "custom_llm"}) == "custom_llm"
    assert llm_provider(None, None, {"class_name": "base_component"}) == "unknown"
    assert llm_provider("llama_index.llms.", None, {}) == "unknown"
    assert llm_model({"model": "m"}) == "m"
    assert llm_model({"deployment_name": "d"}) == "d"
    assert llm_model({}) == "unknown"


# -- tools ------------------------------------------------------------------------------


def test_tool_args() -> None:
    assert tool_args({"kwargs": {"clause": "c"}}) == {"clause": "c"}
    assert tool_args({"args": (), "kwargs": {"ctx": object(), "x": 1}}, drop="ctx") == {"x": 1}
    assert tool_args({"args": ("p",), "kwargs": {}}) == {"args": ["p"], "kwargs": {}}
    assert tool_args({"input": "q", "ctx": 1}, drop="ctx") == {"input": "q"}
    assert tool_args({}) == {}


def test_tool_result() -> None:
    output = ToolOutput(content="c", tool_name="t", raw_input={}, raw_output="c", is_error=True)
    assert tool_result(output) == ("c", True)
    assert tool_result("plain") == ("plain", False)
    assert tool_result({"a": 1}) == ({"a": 1}, False)
    assert tool_result(None) == (None, False)


def test_error_name_never_carries_the_message() -> None:
    assert error_name(ValueError("secret prompt")) == "ValueError"
    assert error_name("not an exception") == "Error"


def test_span_method() -> None:
    assert span_method("FunctionTool.acall-58e3c738-bfe2-4f3c-851f-2cbd3ba842b5") == (
        "FunctionTool",
        "acall",
    )
    assert span_method("outer.<locals>.fn-58e3c738-bfe2-4f3c-851f-2cbd3ba842b5") == (
        "outer.<locals>",
        "fn",
    )
    assert span_method("no-uuid") is None
    assert span_method(None) is None


# -- identity and correlation -----------------------------------------------------------


def test_resolve_agent() -> None:
    tags = {"undenia_agent_id": "tagged", "undenia_agent_name": "Tagged agent"}
    context = AgentContext(agent="researcher", workflow="ResearchFlow")
    assert resolve_agent(tags, context) == ("tagged", "Tagged agent")
    assert resolve_agent({}, context) == ("researcher", "researcher")
    assert resolve_agent({}, AgentContext(agent="Agent", workflow="ResearchFlow")) == (
        "ResearchFlow",
        "ResearchFlow",
    )
    assert resolve_agent({}, AgentContext(workflow="AgentWorkflow")) == ("llamaindex", "llamaindex")
    assert resolve_agent({}, context, ("workflow",)) == ("ResearchFlow", "ResearchFlow")
    assert resolve_agent({}, AgentContext(), default="d") == ("d", "d")
    long = "é" * 300
    agent_id, name = resolve_agent({"undenia_agent_id": long}, AgentContext())
    assert len(agent_id.encode()) <= 256 and name == cut(long, 1024)


def test_call_extra() -> None:
    extra = call_extra(
        "parent-span",
        AgentContext(agent="a", workflow="W"),
        {"llamaindex.run_id": "r1", "other": "ignored"},
        "0.14.0",
    )
    assert extra == {
        "parent_id": "parent-span",
        "llamaindex_workflow": "W",
        "llamaindex_agent": "a",
        "llamaindex_run_id": "r1",
        "via": {"name": "llamaindex", "version": "0.14.0"},
    }
    assert call_extra(None, AgentContext(), {}, None) == {"via": {"name": "llamaindex"}}
    assert "source" not in extra


def test_get_tolerates_raising_properties() -> None:
    class Raises:
        @property
        def role(self) -> str:
            raise RuntimeError("no")

    assert _mapping._get(Raises(), "role") is None
    assert _mapping._get(None, "role") is None


# -- recorded scenarios, replayed through the recorder ----------------------------------


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_fixtures_hold_no_secret(scenario: str) -> None:
    text = json.dumps(load(scenario))
    assert "api_key" not in text
    assert "not-a-real-key" not in text


def _replayed(
    scenario: str, factory: Any, transport: MemoryTransport
) -> tuple[UndeniaRecorder, list[dict[str, Any]]]:
    recorder = UndeniaRecorder(client_factory=factory, default_agent_id="tests")
    replay(recorder, load(scenario)["records"])
    events = events_of(recorder, transport)
    assert recorder.stats.errors == 0
    assert recorder.stats.unmatched_ends == 0
    return recorder, events


def test_replay_chat(factory: Any, transport: MemoryTransport) -> None:
    _, events = _replayed("chat", factory, transport)
    assert kinds(events) == ["llm.request", "llm.response"]
    request, response = (e["data"] for e in events)
    assert request["provider"] == "openai"
    assert request["model"] == "gpt-4o-mini"
    assert request["call_type"] == "chat"
    assert request["request_id"] == response["request_id"]
    assert request["request_id"].startswith("OpenAI.chat-")
    assert request["body_sha256"] == hash_value(
        [{"role": "system", "content": SYSTEM}, {"role": "user", "content": PROMPT}]
    )
    assert response["body_sha256"] == hash_value({"role": "assistant", "content": ANSWER})
    assert (response["tokens_in"], response["tokens_out"]) == (11, 3)
    assert response["response_id"] == "chatcmpl-e2e-1"
    assert "stream" not in response
    assert events[0]["agent"]["id"] == "tests"


def test_replay_stream(factory: Any, transport: MemoryTransport) -> None:
    _, events = _replayed("chat_stream", factory, transport)
    assert kinds(events) == ["llm.request", "llm.response"]
    assert events[1]["data"]["stream"] is True
    assert events[1]["data"]["body_sha256"] == hash_value({"role": "assistant", "content": ANSWER})


def test_replay_errors(factory: Any, transport: MemoryTransport) -> None:
    _, events = _replayed("chat_error", factory, transport)
    assert kinds(events) == ["llm.request", "llm.response"]
    assert events[1]["data"]["error"] == "RateLimitError"
    assert events[1]["data"]["body_sha256"] == content_sha256(b"")


def test_replay_stream_error(factory: Any, transport: MemoryTransport) -> None:
    _, events = _replayed("chat_stream_error", factory, transport)
    assert kinds(events) == ["llm.request", "llm.response"]
    assert events[1]["data"]["error"] == "RateLimitError"


def test_replay_completion(factory: Any, transport: MemoryTransport) -> None:
    _, events = _replayed("completion", factory, transport)
    assert kinds(events) == ["llm.request", "llm.response"]
    assert events[0]["data"]["call_type"] == "completion"
    assert events[0]["data"]["body_sha256"] == content_sha256(PROMPT)
    assert events[1]["data"]["body_sha256"] == content_sha256(ANSWER)


@pytest.mark.parametrize("scenario", ["agent_tool_call", "agent_stream"])
def test_replay_agent(scenario: str, factory: Any, transport: MemoryTransport) -> None:
    _, events = _replayed(scenario, factory, transport)
    assert kinds(events) == [
        "llm.request",
        "llm.response",
        "mcp.call",
        "mcp.result",
        "llm.request",
        "llm.response",
    ]
    assert {e["agent"]["id"] for e in events} == {"contract_agent"}
    call, result = events[2]["data"], events[3]["data"]
    assert call["server"] == "llamaindex:local"
    assert call["tool"] == "lookup_clause"
    assert call["tool_call_id"].startswith("call_e2e_")
    assert call["call_id"] == result["call_id"]
    assert call["args_sha256"] == hash_value({"clause": TOOL_ARG})
    assert result["result_sha256"] == content_sha256(TOOL_RESULT)
    assert call["llamaindex_workflow"] == "FunctionAgent"
    assert call["llamaindex_agent"] == "contract_agent"
    assert call["parent_id"].startswith("BaseWorkflowAgent.call_tool-")
    streamed = scenario == "agent_stream"
    assert all(("stream" in e["data"]) == streamed for e in events if e["kind"] == "llm.response")


def test_replay_agent_tool_error(factory: Any, transport: MemoryTransport) -> None:
    _, events = _replayed("agent_tool_error", factory, transport)
    result = next(e["data"] for e in events if e["kind"] == "mcp.result")
    assert result["error"] == "LookupError"
    assert result["result_sha256"] == content_sha256(b"")
