# SPDX-License-Identifier: Apache-2.0
"""The handler against a real LangChain and LangGraph, with fake chat models (no network)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator, Iterator, Sequence
from typing import Any
from uuid import uuid4

import pytest
from langchain_core.callbacks import (
    AsyncCallbackManagerForLLMRun,
    BaseCallbackHandler,
    CallbackManagerForLLMRun,
)
from langchain_core.language_models.fake_chat_models import (
    FakeListChatModel,
    GenericFakeChatModel,
)
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGenerationChunk
from langchain_core.tools import BaseTool, ToolException, tool
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from undenia.client import Client, TransportError, content_sha256

import langchain_undenia
from langchain_undenia import (
    UndeniaCallbackHandler,
    UndeniaUnavailableError,
    _mapping,
    handler_from_env,
    undenia_config,
    with_mcp_server,
)

from .conftest import PASSES_TOOL_CALL_ID, MemoryTransport, events_of, wait_events

PROMPT = "summarise the payroll file for alice"
ANSWER = "alice earns ZQXSALARY monthly"


class _ProviderError(Exception):
    pass


class ToolModel(GenericFakeChatModel):
    """A fake chat model that accepts bind_tools and streams tool calls.

    It answers from its script whatever the tools; LangChain's own fake does
    not stream messages that hold only tool calls.
    """

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Any:
        return self

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        message = self._generate(messages, stop, None, **kwargs).generations[0].message
        assert isinstance(message, AIMessage)
        chunk = ChatGenerationChunk(
            message=AIMessageChunk(
                content=message.content,
                tool_call_chunks=[
                    {
                        "name": c["name"],
                        "args": json.dumps(c["args"]),
                        "id": c["id"],
                        "index": i,
                        "type": "tool_call_chunk",
                    }
                    for i, c in enumerate(message.tool_calls)
                ],
            )
        )
        if run_manager is not None:
            run_manager.on_llm_new_token(str(message.content), chunk=chunk)
        yield chunk

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        for chunk in self._stream(messages, stop, None, **kwargs):
            if run_manager is not None:
                await run_manager.on_llm_new_token(str(chunk.message.content), chunk=chunk)
            yield chunk


def _script(*messages: AIMessage) -> Iterator[AIMessage]:
    return iter(list(messages))


@tool
def lookup_salary(employee: str) -> str:
    """Look up the salary of an employee."""
    return f"{employee}: ZQXSALARY"


@tool
def broken_tool(query: str) -> str:
    """Always fails."""
    raise RuntimeError(f"cannot read {query}")


@tool
def handled_tool(query: str) -> str:
    """Fails, but LangChain turns the error into a message."""
    raise ToolException(f"bad query {query}")


handled_tool.handle_tool_error = True


def _assert_no_content(transport: MemoryTransport) -> None:
    wire = transport.wire
    for secret in (b"payroll", b"alice", b"ZQXSALARY"):
        assert secret not in wire


# -- chat models ----------------------------------------


def test_invoke(handler: UndeniaCallbackHandler, transport: MemoryTransport) -> None:
    model = GenericFakeChatModel(
        messages=_script(
            AIMessage(
                ANSWER, usage_metadata={"input_tokens": 9, "output_tokens": 5, "total_tokens": 14}
            )
        )
    )
    reply = model.invoke([HumanMessage(PROMPT)], config={"callbacks": [handler]})
    assert reply.content == ANSWER
    req, resp = events_of(handler, transport)
    assert [req["kind"], resp["kind"]] == ["llm.request", "llm.response"]
    assert req["agent"]["id"] == "tests"
    assert req["data"]["body_sha256"] == content_sha256([{"type": "human", "content": PROMPT}])
    assert resp["data"]["body_sha256"] == content_sha256({"type": "ai", "content": ANSWER})
    assert (resp["data"]["tokens_in"], resp["data"]["tokens_out"]) == (9, 5)
    assert "stream" not in resp["data"]
    assert req["data"]["via"]["version"]
    assert handler.stats.llm_calls == 1
    _assert_no_content(transport)


def test_stream_same_hash_as_invoke(
    handler: UndeniaCallbackHandler, transport: MemoryTransport
) -> None:
    model = GenericFakeChatModel(messages=_script(AIMessage(ANSWER)))
    chunks = list(model.stream([HumanMessage(PROMPT)], config={"callbacks": [handler]}))
    assert len(chunks) > 1
    req, resp = events_of(handler, transport)
    assert resp["data"]["stream"] is True
    assert resp["data"]["body_sha256"] == content_sha256({"type": "ai", "content": ANSWER})
    assert req["data"]["body_sha256"] == content_sha256([{"type": "human", "content": PROMPT}])
    _assert_no_content(transport)


async def test_async_invoke_and_stream(
    handler: UndeniaCallbackHandler, transport: MemoryTransport
) -> None:
    model = GenericFakeChatModel(messages=_script(AIMessage(ANSWER), AIMessage(ANSWER)))
    await model.ainvoke(PROMPT, config={"callbacks": [handler]})
    async for _ in model.astream(PROMPT, config={"callbacks": [handler]}):
        pass
    events = events_of(handler, transport)
    assert [e["kind"] for e in events] == ["llm.request", "llm.response"] * 2
    assert events[3]["data"]["stream"] is True
    assert events[1]["data"]["body_sha256"] == events[3]["data"]["body_sha256"]
    _assert_no_content(transport)


def test_model_error(handler: UndeniaCallbackHandler, transport: MemoryTransport) -> None:
    class Failing(GenericFakeChatModel):
        def _generate(self, *args: Any, **kwargs: Any) -> Any:
            raise _ProviderError(f"provider refused {PROMPT}")

    with pytest.raises(_ProviderError):
        Failing(messages=_script()).invoke(PROMPT, config={"callbacks": [handler]})
    req, resp = events_of(handler, transport)
    assert resp["data"]["error"] == "_ProviderError"
    assert resp["data"]["request_id"] == req["data"]["request_id"]
    _assert_no_content(transport)


def test_batch_one_pair_per_prompt(
    handler: UndeniaCallbackHandler, transport: MemoryTransport
) -> None:
    model = FakeListChatModel(responses=["one", "two", "three"])
    model.batch([PROMPT, PROMPT + " again", "third"], config={"callbacks": [handler]})
    events = events_of(handler, transport)
    requests = [e for e in events if e["kind"] == "llm.request"]
    responses = [e for e in events if e["kind"] == "llm.response"]
    assert len(requests) == len(responses) == 3
    assert {e["data"]["request_id"] for e in requests} == {
        e["data"]["request_id"] for e in responses
    }


def test_nested_chain_keeps_parent(
    handler: UndeniaCallbackHandler, transport: MemoryTransport
) -> None:
    from langchain_core.prompts import ChatPromptTemplate

    chain = ChatPromptTemplate.from_messages([("human", "{q}")]) | FakeListChatModel(
        responses=[ANSWER]
    )
    chain.invoke({"q": PROMPT}, config={"callbacks": [handler], "run_name": "payroll-chain"})
    req, _ = events_of(handler, transport)
    assert req["data"]["parent_id"]  # the RunnableSequence
    assert req["agent"]["id"] == "tests"  # the run name is the chain's, not the model's
    _assert_no_content(transport)


def test_run_name_as_agent(handler: UndeniaCallbackHandler, transport: MemoryTransport) -> None:
    model = FakeListChatModel(responses=["ok"]).with_config(run_name="triage-model")
    model.invoke("hi", config={"callbacks": [handler]})
    req, _ = events_of(handler, transport)
    assert req["agent"]["id"] == "triage-model"


# -- tools ----------------------------------------


def test_tools(handler: UndeniaCallbackHandler, transport: MemoryTransport) -> None:
    lookup_salary.invoke({"employee": "alice"}, config={"callbacks": [handler]})
    with pytest.raises(RuntimeError):
        broken_tool.invoke({"query": "payroll"}, config={"callbacks": [handler]})
    handled_tool.invoke({"query": "payroll"}, config={"callbacks": [handler]})
    events = events_of(handler, transport)
    assert [e["kind"] for e in events] == ["mcp.call", "mcp.result"] * 3
    assert events[0]["data"]["server"] == "langchain:local"
    assert events[0]["data"]["tool"] == "lookup_salary"
    assert events[0]["data"]["args_sha256"] == content_sha256({"employee": "alice"})
    assert events[1]["data"]["result_sha256"] == content_sha256("alice: ZQXSALARY")
    assert events[3]["data"]["error"] == "RuntimeError"
    assert "error" not in events[5]["data"]
    assert handler.stats.tool_calls == 3
    _assert_no_content(transport)


def test_tool_error_handled_as_message(
    handler: UndeniaCallbackHandler, transport: MemoryTransport
) -> None:
    handled_tool.invoke(
        {"name": "handled_tool", "args": {"query": "payroll"}, "id": "call_7", "type": "tool_call"},
        config={"callbacks": [handler]},
    )
    call, result = events_of(handler, transport)
    assert call["data"].get("tool_call_id") == ("call_7" if PASSES_TOOL_CALL_ID else None)
    assert result["data"]["tool_status"] == "error"


def test_mcp_server_name(handler: UndeniaCallbackHandler, transport: MemoryTransport) -> None:
    @tool
    def read_file(path: str) -> str:
        """Read a file."""
        return "ZQXSALARY"

    (marked,) = with_mcp_server([read_file], "filesystem")
    marked.invoke({"path": "/payroll"}, config={"callbacks": [handler]})
    call, result = events_of(handler, transport)
    assert call["data"]["server"] == result["data"]["server"] == "filesystem"
    with pytest.raises(ValueError, match="server"):
        with_mcp_server([read_file], "")
    _assert_no_content(transport)


# -- LangGraph ----------------------------------------


def _react_graph(model: ToolModel, tools: list[BaseTool], name: str | None) -> Any:
    bound = model.bind_tools(tools)

    def call_model(state: MessagesState) -> dict[str, list[BaseMessage]]:
        return {"messages": [bound.invoke(state["messages"])]}

    builder = StateGraph(MessagesState)
    builder.add_node("agent", call_model)
    builder.add_node("tools", ToolNode(tools))
    builder.add_edge(START, "agent")
    builder.add_conditional_edges("agent", tools_condition)
    builder.add_edge("tools", "agent")
    return builder.compile(name=name) if name else builder.compile()


def _tool_turn() -> ToolModel:
    return ToolModel(
        messages=_script(
            AIMessage(
                "",
                tool_calls=[
                    {"name": "lookup_salary", "args": {"employee": "alice"}, "id": "call_1"}
                ],
            ),
            AIMessage(ANSWER),
        )
    )


def test_langgraph_named_graph(handler: UndeniaCallbackHandler, transport: MemoryTransport) -> None:
    graph = _react_graph(_tool_turn(), [lookup_salary], "hr-agent")
    out = graph.invoke(
        {"messages": [HumanMessage(PROMPT)]},
        config={"callbacks": [handler], "configurable": {"thread_id": "user-alice"}},
    )
    assert out["messages"][-1].content == ANSWER
    events = events_of(handler, transport)
    kinds = [e["kind"] for e in events]
    assert kinds == [
        "llm.request",
        "llm.response",
        "mcp.call",
        "mcp.result",
        "llm.request",
        "llm.response",
    ]
    assert {e["agent"]["id"] for e in events} == {"hr-agent"}
    assert {e["data"]["langgraph_graph"] for e in events} == {"hr-agent"}
    assert [e["data"]["langgraph_node"] for e in events] == ["agent"] * 2 + ["tools"] * 2 + [
        "agent"
    ] * 2
    if PASSES_TOOL_CALL_ID:
        assert events[2]["data"]["tool_call_id"] == "call_1"
    assert {e["data"]["thread_sha256"] for e in events} == {content_sha256("user-alice")}
    # The second model call saw the tool result: its request hash differs.
    assert events[0]["data"]["body_sha256"] != events[4]["data"]["body_sha256"]
    _assert_no_content(transport)


def test_langgraph_subgraph_is_the_agent(
    handler: UndeniaCallbackHandler, transport: MemoryTransport
) -> None:
    inner = _react_graph(_tool_turn(), [lookup_salary], "researcher")
    outer = StateGraph(MessagesState)
    outer.add_node("research", inner)
    outer.add_edge(START, "research")
    outer.add_edge("research", END)
    graph = outer.compile(name="supervisor")
    graph.invoke({"messages": [HumanMessage(PROMPT)]}, config={"callbacks": [handler]})
    events = events_of(handler, transport)
    assert len(events) == 6
    assert {e["agent"]["id"] for e in events} == {"researcher"}


def test_langgraph_unnamed_graph_and_node_source(factory: Any, transport: MemoryTransport) -> None:
    handler = UndeniaCallbackHandler(client_factory=factory, agent_from=("graph", "node"))
    graph = _react_graph(_tool_turn(), [lookup_salary], None)
    graph.invoke({"messages": [HumanMessage(PROMPT)]}, config={"callbacks": [handler]})
    events = events_of(handler, transport)
    # "LangGraph" (the default name) is not an identity: the node name is used.
    # One client per agent: events of different agents may arrive in any order.
    by_kind = {(e["kind"], e["agent"]["id"]) for e in events}
    assert by_kind == {
        ("llm.request", "agent"),
        ("llm.response", "agent"),
        ("mcp.call", "tools"),
        ("mcp.result", "tools"),
    }
    assert len(events) == 6
    assert events[0]["data"]["langgraph_graph"] == "LangGraph"


async def test_langgraph_async_stream_with_config_helper(
    handler: UndeniaCallbackHandler, transport: MemoryTransport
) -> None:
    graph = _react_graph(_tool_turn(), [lookup_salary], "hr-agent")
    config = undenia_config(
        "billing-team",
        handler=handler,
        agent_name="Billing team",
        config={"configurable": {"thread_id": "t1"}},
    )
    async for _ in graph.astream(
        {"messages": [HumanMessage(PROMPT)]}, config=config, stream_mode="messages"
    ):
        pass
    events = events_of(handler, transport)
    assert len(events) == 6
    assert {e["agent"]["id"] for e in events} == {"billing-team"}
    assert {e["agent"]["name"] for e in events} == {"Billing team"}
    assert events[1]["data"]["stream"] is True  # stream_mode="messages" streams the model
    _assert_no_content(transport)


def test_undenia_config_keeps_existing_callbacks(handler: UndeniaCallbackHandler) -> None:
    class Other(BaseCallbackHandler):
        pass

    other = Other()
    config = undenia_config(handler=handler, config={"callbacks": [other], "tags": ["x"]})
    assert config["callbacks"] == [other, handler]
    assert config["tags"] == ["x"]
    assert "metadata" not in config or "undenia_agent_id" not in config["metadata"]


def test_undenia_config_default_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(langchain_undenia._config, "_default", None)
    monkeypatch.setenv("UNDENIA_ENDPOINT", "https://gateway.invalid")
    config = undenia_config("a")
    (chosen,) = config["callbacks"]  # type: ignore[misc]
    assert chosen is langchain_undenia.default_handler()
    assert config["metadata"]["undenia_agent_id"] == "a"


# -- enable(): every run of the process ----------------------------------------


def test_enable_records_runs_in_other_threads(
    handler: UndeniaCallbackHandler, transport: MemoryTransport
) -> None:
    assert langchain_undenia.enable(handler) is handler
    try:
        model = FakeListChatModel(responses=["a", "b"])
        model.invoke("no callbacks passed")
        worker = threading.Thread(target=lambda: model.invoke("from a thread"))
        worker.start()
        worker.join()
        # The same handler in the config does not record the call twice.
        model.invoke("again", config={"callbacks": [handler]})
    finally:
        langchain_undenia.disable()
    FakeListChatModel(responses=["c"]).invoke("after disable")
    events = events_of(handler, transport)
    assert len(events) == 6


def test_enable_default_handler(
    monkeypatch: pytest.MonkeyPatch, handler: UndeniaCallbackHandler
) -> None:
    monkeypatch.setattr(langchain_undenia._config, "_default", handler)
    try:
        assert langchain_undenia.enable() is handler
    finally:
        langchain_undenia.disable()
    langchain_undenia.disable()  # idempotent


# -- strict mode ----------------------------------------


class _Down:
    def send(self, batch: list[bytes]) -> None:
        raise TransportError("down", retryable=True)


def test_strict_accepts_and_marks(transport: MemoryTransport) -> None:
    client = Client(agent_id="strict", transport=transport, flush_interval=0.01)
    handler = UndeniaCallbackHandler(client, strict=True)
    FakeListChatModel(responses=["ok"]).invoke("hi", config={"callbacks": [handler]})
    lookup_salary.invoke({"employee": "bob"}, config={"callbacks": [handler]})
    # Starts are sent at once, ends through the queue: compare by kind.
    events = {e["kind"]: e for e in events_of(handler, transport)}
    assert set(events) == {"llm.request", "llm.response", "mcp.call", "mcp.result"}
    assert events["llm.request"]["data"]["declared_before_call"] is True
    assert events["mcp.call"]["data"]["declared_before_call"] is True
    assert "declared_before_call" not in events["llm.response"]["data"]
    assert handler.stats.strict_declared == 2
    handler.close()
    client.close()


def test_strict_refuses_when_undenia_is_down() -> None:
    client = Client(agent_id="strict", transport=_Down(), flush_interval=0.01, max_retries=0)
    handler = UndeniaCallbackHandler(client, strict=True)
    called: list[str] = []

    @tool
    def side_effect(x: str) -> str:
        """Must not run."""
        called.append(x)
        return x

    class Counting(FakeListChatModel):
        def _call(self, *args: Any, **kwargs: Any) -> str:
            called.append("model")
            return "never"

    with pytest.raises(UndeniaUnavailableError):
        Counting(responses=["x"]).invoke("hi", config={"callbacks": [handler]})
    with pytest.raises(UndeniaUnavailableError):
        side_effect.invoke({"x": "y"}, config={"callbacks": [handler]})
    assert called == []
    assert handler.stats.strict_refused == 2
    client.close(timeout=0.1)


def test_strict_refuses_on_connector_error() -> None:
    def broken_factory(agent_id: str, agent_name: str) -> Client:
        raise RuntimeError("factory broken")

    handler = UndeniaCallbackHandler(client_factory=broken_factory, strict=True)
    with pytest.raises(UndeniaUnavailableError):
        FakeListChatModel(responses=["x"]).invoke("hi", config={"callbacks": [handler]})
    with pytest.raises(UndeniaUnavailableError):
        lookup_salary.invoke({"employee": "x"}, config={"callbacks": [handler]})
    assert handler.stats.errors == 2


# -- failure isolation ----------------------------------------


class _Slow:
    def send(self, batch: list[bytes]) -> None:
        time.sleep(2)
        raise TransportError("timeout", retryable=True)


def test_undenia_down_never_breaks_or_slows_the_host() -> None:
    errors: list[str] = []

    def make(agent_id: str, agent_name: str) -> Client:
        return Client(
            agent_id=agent_id, transport=_Slow(), flush_interval=0.01, queue_size=4, max_retries=0
        )

    handler = UndeniaCallbackHandler(client_factory=make, on_error=errors.append)
    model = FakeListChatModel(responses=["ok"])
    started = time.monotonic()
    for _ in range(20):
        assert model.invoke("hi", config={"callbacks": [handler]}).content == "ok"
        lookup_salary.invoke({"employee": "x"}, config={"callbacks": [handler]})
    assert time.monotonic() - started < 1.5
    stats = handler.stats
    assert stats.dropped_queue_full > 0
    assert stats.llm_calls == 20


class _Gate(MemoryTransport):
    def __init__(self) -> None:
        super().__init__()
        self.open = threading.Event()

    def send(self, batch: list[bytes]) -> None:
        self.open.wait(5)
        super().send(batch)


def test_connector_dropped_is_chained() -> None:
    transport = _Gate()
    client = Client(
        agent_id="x", transport=transport, queue_size=1, batch_size=1, flush_interval=0.01
    )
    handler = UndeniaCallbackHandler(client)
    model = FakeListChatModel(responses=["a"])
    for _ in range(3):
        model.invoke("hi", config={"callbacks": [handler]})
    assert handler.stats.dropped_queue_full >= 1
    transport.open.set()
    client.flush()
    FakeListChatModel(responses=["c"]).invoke("hi", config={"callbacks": [handler]})
    client.flush()
    events = transport.events
    assert events[-1]["data"]["connector_dropped"] >= 1
    client.close()


def test_internal_errors_are_counted_not_raised(
    monkeypatch: pytest.MonkeyPatch, factory: Any
) -> None:
    def explode(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("bug")

    def bad_callback(message: str) -> None:
        raise RuntimeError("callback bug")

    handler = UndeniaCallbackHandler(client_factory=factory, on_error=bad_callback)
    monkeypatch.setattr(langchain_undenia._handler, "hash_value", explode)
    assert (
        FakeListChatModel(responses=["ok"]).invoke("hi", config={"callbacks": [handler]}).content
        == "ok"
    )
    assert lookup_salary.invoke({"employee": "x"}, config={"callbacks": [handler]})
    stats = handler.stats
    assert stats.errors == 2
    assert stats.last_error == "langchain-undenia: ValueError"
    # Ends without a start are counted, not raised.
    handler.on_llm_end({"generations": []}, run_id=uuid4())
    handler.on_tool_end("x", run_id=uuid4())
    handler.on_llm_error(ValueError(), run_id=uuid4())
    handler.on_tool_error(ValueError(), run_id=uuid4())
    assert handler.stats.unmatched_ends == 6


def test_errors_inside_end_hooks(monkeypatch: pytest.MonkeyPatch, factory: Any) -> None:
    handler = UndeniaCallbackHandler(client_factory=factory)
    real = _mapping.hash_value
    calls = {"n": 0}

    def fail_on_second(value: object) -> str:
        calls["n"] += 1
        if calls["n"] % 2 == 0:
            raise ValueError("bug")
        return real(value)

    monkeypatch.setattr(langchain_undenia._handler, "hash_value", fail_on_second)
    FakeListChatModel(responses=["ok"]).invoke("hi", config={"callbacks": [handler]})
    lookup_salary.invoke({"employee": "x"}, config={"callbacks": [handler]})

    class Failing(FakeListChatModel):
        def _call(self, *args: Any, **kwargs: Any) -> str:
            raise _ProviderError

    with pytest.raises(_ProviderError):
        Failing(responses=["x"]).invoke("hi", config={"callbacks": [handler]})
    with pytest.raises(RuntimeError):
        broken_tool.invoke({"query": "x"}, config={"callbacks": [handler]})
    assert handler.stats.errors == 4
    # A broken chain hook is caught too.
    handler.on_chain_start(None, {}, run_id=uuid4(), tags=object())  # type: ignore[arg-type]
    assert handler.stats.errors == 5


def test_pending_and_chain_maps_are_bounded(monkeypatch: pytest.MonkeyPatch, factory: Any) -> None:
    monkeypatch.setattr(langchain_undenia._handler, "MAX_PENDING", 3)
    monkeypatch.setattr(langchain_undenia._handler, "MAX_CHAINS", 3)
    handler = UndeniaCallbackHandler(client_factory=factory)
    for _ in range(5):
        handler.on_chat_model_start({}, [[]], run_id=uuid4())
        handler.on_chain_start({"name": "c"}, {}, run_id=uuid4())
    assert handler.stats.pending_evicted == 2
    assert len(handler._chains) == 3
    handler.on_chain_error(ValueError(), run_id=uuid4())


def test_client_eviction_and_close(transport: MemoryTransport, factory: Any) -> None:
    handler = UndeniaCallbackHandler(client_factory=factory, max_clients=2)
    for name in ("a", "b", "c", "a"):
        FakeListChatModel(responses=["x"]).invoke(
            "hi", config={"callbacks": [handler], "metadata": {"undenia_agent_id": name}}
        )
    events = wait_events(transport, 8)
    assert len(events) == 8
    assert handler.close()
    stats = handler.stats
    assert stats.clients == 0
    assert stats.queued == 8
    FakeListChatModel(responses=["x"]).invoke("hi", config={"callbacks": [handler]})
    assert handler.flush()


def test_endpoint_and_options() -> None:
    handler = UndeniaCallbackHandler("https://gateway.invalid", token="t", queue_size=5)  # noqa: S106
    client = handler._client("a", "a")
    assert client.agent == {"id": "a", "name": "a"}
    handler.close(timeout=0.1)
    with pytest.raises(ValueError, match="unknown agent sources"):
        UndeniaCallbackHandler(agent_from=("nope",))
    with pytest.raises(ValueError, match="default_agent_id"):
        UndeniaCallbackHandler(default_agent_id="")
    with pytest.raises(ValueError, match="max_clients"):
        UndeniaCallbackHandler(max_clients=0)


def test_handler_from_env() -> None:
    handler = handler_from_env(
        {
            "UNDENIA_ENDPOINT": "https://gateway.invalid",
            "UNDENIA_LANGCHAIN_AGENT_FROM": "node, graph",
            "UNDENIA_LANGCHAIN_DEFAULT_AGENT": "my-app",
            "UNDENIA_LANGCHAIN_STRICT": "yes",
        }
    )
    assert handler._agent_from == ("node", "graph")
    assert handler._default_agent_id == "my-app"
    assert handler.raise_error is True
    default = handler_from_env({})
    assert default._default_agent_id == "langchain"
    assert default.raise_error is False


def test_concurrent_runs_pair_correctly(
    handler: UndeniaCallbackHandler, transport: MemoryTransport
) -> None:
    model = FakeListChatModel(responses=["x"] * 200)

    async def many() -> None:
        await asyncio.gather(
            *(model.ainvoke(f"q{i}", config={"callbacks": [handler]}) for i in range(50))
        )

    asyncio.run(many())
    events = events_of(handler, transport)
    requests = {e["data"]["request_id"] for e in events if e["kind"] == "llm.request"}
    responses = {e["data"]["request_id"] for e in events if e["kind"] == "llm.response"}
    assert len(requests) == 50
    assert requests == responses
