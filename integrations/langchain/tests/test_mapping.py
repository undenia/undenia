# SPDX-License-Identifier: Apache-2.0
"""The mapping, on callback arguments recorded from a real LangChain (tests/fixtures)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import ToolMessage
from undenia.client import content_sha256

from langchain_undenia import UndeniaCallbackHandler
from langchain_undenia._mapping import (
    LOCAL_SERVER,
    RunContext,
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
    run_extra,
    to_jsonable,
    token_usage,
    tool_args,
    tool_server,
)

from .conftest import MemoryTransport, events_of

FIXTURES = Path(__file__).parent / "fixtures"
EMPTY_SHA = content_sha256(b"")


class _Error(Exception):
    pass


def _load(name: str) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = json.loads((FIXTURES / f"{name}.json").read_text())
    return calls


def replay(handler: UndeniaCallbackHandler, name: str) -> list[dict[str, Any]]:
    """Feed a recorded sequence of hook calls to the handler (dicts stand for objects)."""
    calls = _load(name)
    for call in calls:
        hook = call.pop("hook")
        if "__exception__" in str(call.get("error")):
            error_cls = type(call["error"]["__exception__"], (Exception,), {})
            call["error"] = error_cls("<message that must not leak>")
        if hook in {"on_chat_model_start", "on_llm_start", "on_tool_start"}:
            first = call.pop("serialized")
            second = call.pop(
                "messages"
                if hook == "on_chat_model_start"
                else "prompts"
                if hook == "on_llm_start"
                else "input_str"
            )
            getattr(handler, hook)(first, second, **call)
        elif hook == "on_llm_end":
            handler.on_llm_end(call.pop("response"), **call)
        elif hook == "on_tool_end":
            output = call.pop("output")
            if isinstance(output, dict) and output.get("type") == "tool":
                output = ToolMessage.model_validate(output)
            handler.on_tool_end(output, **call)
        else:
            getattr(handler, hook)(call.pop("error"), **call)
    return calls


def _hook(name: str, hook: str) -> dict[str, Any]:
    return next(c for c in _load(name) if c["hook"] == hook)


# -- fixtures replayed through the handler ----------------------------------------


def test_chat_invoke_fixture(handler: UndeniaCallbackHandler, transport: MemoryTransport) -> None:
    replay(handler, "chat_invoke")
    req, resp = events_of(handler, transport)
    assert (req["kind"], resp["kind"]) == ("llm.request", "llm.response")
    start = _hook("chat_invoke", "on_chat_model_start")
    assert req["agent"]["id"] == "fixture-agent"
    assert req["data"]["request_id"] == start["run_id"] == resp["data"]["request_id"]
    assert req["data"]["provider"] == "genericfakechatmodel"
    assert req["data"]["model"] == "GenericFakeChatModel"
    assert req["data"]["call_type"] == "chat"
    assert req["data"]["via"]["name"] == "langchain"
    assert "source" not in req["data"]
    expected = [
        {"type": "system", "content": "<system prompt>"},
        {"type": "human", "content": "<user prompt>"},
    ]
    assert req["data"]["body_sha256"] == content_sha256(expected)
    assert resp["data"]["body_sha256"] == content_sha256({"type": "ai", "content": "<answer>"})
    assert (resp["data"]["tokens_in"], resp["data"]["tokens_out"]) == (12, 4)
    assert "response_id" not in resp["data"]  # LangChain's own run id is not repeated
    assert isinstance(resp["data"]["duration_ms"], int)
    assert b"<user prompt>" not in transport.wire and b"<answer>" not in transport.wire


def test_stream_hashes_like_invoke(
    handler: UndeniaCallbackHandler, transport: MemoryTransport
) -> None:
    replay(handler, "chat_stream")
    req, resp = events_of(handler, transport)
    # Same prompt as chat_invoke: the request hash does not depend on message ids.
    invoke_body = request_body(messages=_hook("chat_invoke", "on_chat_model_start")["messages"])
    assert req["data"]["body_sha256"] == hash_value(invoke_body)
    # The aggregated chunk is hashed as an "ai" message, not "AIMessageChunk".
    assert resp["data"]["body_sha256"] == content_sha256(
        {"type": "ai", "content": "<streamed answer>"}
    )


def test_chat_error_fixture(handler: UndeniaCallbackHandler, transport: MemoryTransport) -> None:
    replay(handler, "chat_error")
    _req, resp = events_of(handler, transport)
    assert resp["data"]["error"] == "ConnectionError"
    assert resp["data"]["body_sha256"] == EMPTY_SHA
    assert resp["data"]["tokens_out"] == 0
    assert b"must not leak" not in transport.wire


def test_text_llm_fixture(handler: UndeniaCallbackHandler, transport: MemoryTransport) -> None:
    replay(handler, "llm_invoke")
    req, resp = events_of(handler, transport)
    assert req["data"]["call_type"] == "llm"
    assert req["data"]["body_sha256"] == content_sha256("<prompt>")
    assert resp["data"]["body_sha256"] == content_sha256("<answer>")


def test_chat_list_fixture(handler: UndeniaCallbackHandler, transport: MemoryTransport) -> None:
    replay(handler, "chat_list")
    req, resp = events_of(handler, transport)
    assert req["data"]["provider"] == "fakelistchatmodel"
    assert resp["data"]["tokens_in"] == 0


def test_tool_fixtures(handler: UndeniaCallbackHandler, transport: MemoryTransport) -> None:
    replay(handler, "tool_invoke")
    replay(handler, "tool_call")
    replay(handler, "tool_error")
    events = events_of(handler, transport)
    assert [e["kind"] for e in events] == ["mcp.call", "mcp.result"] * 3
    call, result = events[0], events[1]
    assert call["data"]["server"] == LOCAL_SERVER
    assert call["data"]["tool"] == "lookup"
    assert call["data"]["args_sha256"] == content_sha256({"account": "<arg>", "limit": 2})
    assert result["data"]["result_sha256"] == content_sha256("<tool result>")
    assert result["data"]["call_id"] == call["data"]["call_id"]
    # A tool call from a model: LangChain returns a ToolMessage, hashed as its view.
    tc_call, tc_result = events[2], events[3]
    assert tc_call["data"]["tool_call_id"] == "call_fixture1"
    assert tc_result["data"]["result_sha256"] == content_sha256(
        {
            "type": "tool",
            "content": "<tool result>",
            "name": "lookup",
            "tool_call_id": "call_fixture1",
        }
    )
    err = events[5]
    assert err["data"]["error"] == "RuntimeError"
    assert err["data"]["result_sha256"] == EMPTY_SHA
    for secret in (b"<arg>", b"<tool result>", b"must not leak"):
        assert secret not in transport.wire


# -- pure functions ----------------------------------------


def test_message_view_fields() -> None:
    msg = {
        "type": "AIMessageChunk",
        "content": [{"type": "text", "text": "x"}],
        "name": "bot",
        "id": "ignored",
        "tool_calls": [{"name": "t", "args": {"a": 1}, "id": "c1", "type": "tool_call"}],
        "response_metadata": {"ignored": True},
    }
    assert message_view(msg) == {
        "type": "ai",
        "content": [{"type": "text", "text": "x"}],
        "name": "bot",
        "tool_calls": [{"name": "t", "args": {"a": 1}, "id": "c1"}],
    }
    assert (
        message_view({"type": "tool", "content": "r", "tool_call_id": "c1"})["tool_call_id"] == "c1"
    )
    assert message_view(object())["type"] == "unknown"


def test_request_body_shapes() -> None:
    one = [[{"type": "human", "content": "a"}]]
    assert request_body(messages=one) == [{"type": "human", "content": "a"}]
    two = [[{"type": "human", "content": "a"}], [{"type": "human", "content": "b"}]]
    assert request_body(messages=two) == [
        [{"type": "human", "content": "a"}],
        [{"type": "human", "content": "b"}],
    ]
    assert request_body(prompts=["p"]) == "p"
    assert request_body(prompts=["p", "q"]) == ["p", "q"]
    assert request_body() is None
    assert request_body(messages=["not a list"]) == "not a list"


def test_response_body_and_usage() -> None:
    gen = {
        "text": "x",
        "message": {
            "type": "ai",
            "content": "x",
            "id": "chatcmpl-9",
            "usage_metadata": {"input_tokens": 3, "output_tokens": 2},
        },
    }
    response = {"generations": [[gen, {"text": "y"}]]}
    assert response_body(response) == [{"type": "ai", "content": "x"}, "y"]
    assert token_usage(response) == (3, 2)
    assert response_id(response) == "chatcmpl-9"
    assert response_body({"generations": [[]]}) is None
    assert response_body({"generations": "bad"}) is None
    assert token_usage(
        {
            "generations": [],
            "llm_output": {"token_usage": {"prompt_tokens": 7, "completion_tokens": 1}},
        }
    ) == (7, 1)
    assert token_usage(
        {"generations": [], "llm_output": {"usage": {"input_tokens": 5, "output_tokens": 6.0}}}
    ) == (5, 6)
    assert token_usage(
        {
            "generations": [],
            "llm_output": {"usage": {"input_tokens": True, "output_tokens": float("nan")}},
        }
    ) == (0, 0)
    assert token_usage({"generations": []}) == (0, 0)
    assert response_id({"generations": [[{"message": {"id": "run-abc"}}]]}) is None


def test_provider_and_model_fallbacks() -> None:
    assert llm_provider({"ls_provider": "openai"}, None) == "openai"
    assert llm_provider({}, {"id": ["x", "ChatThing"]}) == "ChatThing"
    assert llm_provider({}, None) == "unknown"
    assert llm_model({"ls_model_name": "gpt-x"}, {}, None) == "gpt-x"
    assert llm_model({}, {"model_name": "m2"}, None) == "m2"
    assert llm_model({}, {}, {"name": "Cls"}) == "Cls"
    assert llm_model({}, {}, None) == "unknown"


def test_tool_helpers() -> None:
    assert tool_server({"undenia_mcp_server": "files"}) == "files"
    assert tool_server({"mcp_server_name": "db"}) == "db"
    assert tool_server({}) == LOCAL_SERVER
    assert tool_args("raw", {"a": 1}) == {"a": 1}
    assert tool_args("raw", None) == "raw"
    assert error_name(KeyError("secret")) == "KeyError"
    assert error_name("not an exception") == "Error"


def test_resolve_agent_sources() -> None:
    ctx = RunContext(graph="supervisor", node="research")
    meta = {"undenia_agent_id": "billing", "undenia_agent_name": "Billing bot"}
    assert resolve_agent(meta, ctx, "run") == ("billing", "Billing bot")
    assert resolve_agent({}, ctx, "run") == ("supervisor", "supervisor")
    assert resolve_agent({}, RunContext(graph="LangGraph"), "run") == ("run", "run")
    assert resolve_agent({}, RunContext(), None) == ("langchain", "langchain")
    assert resolve_agent({}, ctx, None, sources=("node",)) == ("research", "research")
    assert resolve_agent({"langgraph_node": "n"}, RunContext(), None, sources=("node",)) == (
        "n",
        "n",
    )
    long_id = "é" * 300
    agent_id, _ = resolve_agent({"undenia_agent_id": long_id}, ctx, None)
    assert len(agent_id.encode()) <= 256


def test_run_extra() -> None:
    extra = run_extra(
        {"langgraph_node": "n", "langgraph_step": 3, "thread_id": "user@example.com"},
        RunContext(graph="g"),
        "parent-1",
        "1.2.3",
    )
    assert extra["parent_id"] == "parent-1"
    assert extra["langgraph_graph"] == "g"
    assert extra["langgraph_node"] == "n"
    assert extra["langgraph_step"] == 3
    assert extra["thread_sha256"] == content_sha256("user@example.com")
    assert extra["via"] == {"name": "langchain", "version": "1.2.3"}
    bare = run_extra({"langgraph_step": True, "thread_id": ""}, RunContext(), None, None)
    assert bare == {"via": {"name": "langchain"}}


def test_to_jsonable_edge_cases() -> None:
    class Dumps:
        def model_dump(self, mode: str) -> dict[str, int]:
            return {"a": 1}

    class BadDump:
        def model_dump(self, mode: str) -> None:
            raise _Error

        def __str__(self) -> str:
            return "bad"

    assert to_jsonable(Dumps()) == {"a": 1}
    assert to_jsonable(BadDump()) == "bad"
    assert to_jsonable(b"\x00") == content_sha256(b"\x00")
    assert to_jsonable((1, 2)) == [1, 2]
    deep: Any = "x"
    for _ in range(40):
        deep = [deep]
    assert "<nested too deeply>" in json.dumps(to_jsonable(deep))
    assert hash_value(None) == EMPTY_SHA


def test_cut() -> None:
    assert cut("abc", 2) == "ab"
    assert cut("é", 1) == ""
    assert cut("abc") == "abc"


@pytest.mark.parametrize(
    "name", sorted(p.stem for p in FIXTURES.glob("*.json") if p.stem != "parity")
)
def test_fixtures_hold_no_real_ids(name: str) -> None:
    text = (FIXTURES / f"{name}.json").read_text()
    assert "00000000-0000-7000-8000-" in text


def test_parity_vectors_are_current() -> None:
    """parity.json (checked by the TypeScript tests) matches the Python mapping."""
    from . import capture

    before = (FIXTURES / "parity.json").read_text()
    capture.parity()
    assert (FIXTURES / "parity.json").read_text() == before
