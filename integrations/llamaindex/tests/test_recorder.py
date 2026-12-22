# SPDX-License-Identifier: Apache-2.0
"""The recorder against a real LlamaIndex, with a scripted LLM (no network)."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Any, cast

import pytest
from llama_index.core.agent.workflow import AgentWorkflow, FunctionAgent, ReActAgent
from llama_index.core.base.llms.types import ChatMessage
from llama_index.core.instrumentation import get_dispatcher  # type: ignore[attr-defined]
from llama_index.core.llms.callbacks import llm_chat_callback
from llama_index.core.tools import FunctionTool, ToolOutput
from llama_index.core.tools.types import BaseTool, BaseToolAsyncAdapter, ToolMetadata
from llama_index.core.workflow import Context, StartEvent, StopEvent, Workflow, step
from undenia.client import Client, TransportError, content_sha256

import undenia_llamaindex
from undenia_llamaindex import (
    UndeniaRecorder,
    _mapping,
    _recorder,
    disable,
    enable,
    recorder_from_env,
    undenia_agent,
    with_mcp_server,
)

from .conftest import MemoryTransport, events_of, kinds
from .fakes import USAGE, DelegatingLLM, LazyDelegatingLLM, ScriptedLLM, call

PROMPT = "summarise the indemnity clause for acme"
ANSWER = "acme is covered up to ZQXLIMIT"
TOOL_ARG = "clause-ZQX-14"
TOOL_RESULT = "ZQX clause text"
MESSAGES = [
    ChatMessage(role="system", content="SYSTEM-ZQX"),
    ChatMessage(role="user", content=PROMPT),
]


def lookup_clause(clause: str) -> str:
    """Look up the text of a clause."""
    return TOOL_RESULT


def broken_lookup(clause: str) -> str:
    """Always fails."""
    raise LookupError(f"secret {clause}")


def tool(fn: Any = lookup_clause, name: str = "lookup_clause") -> FunctionTool:
    return FunctionTool.from_defaults(fn, name=name)


def agent(
    llm: ScriptedLLM, *tools: Any, name: str = "contract_agent", **kwargs: Any
) -> FunctionAgent:
    return FunctionAgent(
        name=name,
        description="Reviews contracts.",
        tools=list(tools) or [tool()],
        llm=llm,
        system_prompt="SYSTEM-ZQX",
        streaming=kwargs.pop("streaming", False),
        **kwargs,
    )


async def run(workflow: Any, prompt: str = PROMPT) -> Any:
    return await workflow.run(user_msg=prompt)


def data(events: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [e["data"] for e in events if e["kind"] == kind]


# -- direct LLM calls -----------------------------------------------------------------


def test_chat(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    llm = ScriptedLLM(script=[ANSWER])
    response = llm.chat(MESSAGES)
    assert response.message.content == ANSWER
    events = events_of(recorder, transport)
    assert kinds(events) == ["llm.request", "llm.response"]
    request, answer = events[0]["data"], events[1]["data"]
    assert request["model"] == "scripted-model"
    assert request["provider"] == "ScriptedLLM"
    assert request["request_id"] == answer["request_id"]
    assert request["request_id"].startswith("ScriptedLLM.chat-")
    assert request["body_sha256"] == _mapping.hash_value(
        [{"role": "system", "content": "SYSTEM-ZQX"}, {"role": "user", "content": PROMPT}]
    )
    assert answer["body_sha256"] == _mapping.hash_value({"role": "assistant", "content": ANSWER})
    assert (answer["tokens_in"], answer["tokens_out"]) == (
        USAGE["prompt_tokens"],
        USAGE["completion_tokens"],
    )
    assert answer["response_id"] == "resp-1"
    assert answer["duration_ms"] >= 0
    assert request["via"]["name"] == "llamaindex"
    assert request["via"]["version"]
    assert "source" not in request
    assert events[0]["agent"]["id"] == "tests"


async def test_async_and_streamed_chat(
    recorder: UndeniaRecorder, transport: MemoryTransport
) -> None:
    llm = ScriptedLLM(script=[ANSWER, ANSWER, ANSWER])
    await llm.achat(MESSAGES)
    streamed = "".join([r.delta or "" async for r in await llm.astream_chat(MESSAGES)])
    assert streamed == ANSWER
    sync_streamed = "".join(r.delta or "" for r in llm.stream_chat(MESSAGES))
    assert sync_streamed == ANSWER
    responses = data(events_of(recorder, transport), "llm.response")
    assert len(responses) == 3
    assert "stream" not in responses[0]
    assert responses[1]["stream"] is True and responses[2]["stream"] is True
    # The same answer hashes the same way, streamed or not.
    assert len({r["body_sha256"] for r in responses}) == 1


def test_completion(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    llm = ScriptedLLM(script=[ANSWER, ANSWER])
    assert llm.complete(PROMPT).text == ANSWER
    assert "".join(r.delta or "" for r in llm.stream_complete(PROMPT)) == ANSWER
    events = events_of(recorder, transport)
    assert kinds(events) == ["llm.request", "llm.response"] * 2
    assert events[0]["data"]["call_type"] == "completion"
    assert events[0]["data"]["body_sha256"] == content_sha256(PROMPT)
    assert events[1]["data"]["body_sha256"] == content_sha256(ANSWER)
    assert events[3]["data"]["stream"] is True
    assert events[3]["data"]["body_sha256"] == content_sha256(ANSWER)


async def test_async_completion(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    llm = ScriptedLLM(script=[ANSWER, ANSWER])
    await llm.acomplete(PROMPT)
    async for _ in await llm.astream_complete(PROMPT):
        pass
    assert kinds(events_of(recorder, transport)) == ["llm.request", "llm.response"] * 2


def test_failed_chat(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    llm = ScriptedLLM(script=[ConnectionError(PROMPT)])
    with pytest.raises(ConnectionError):
        llm.chat(MESSAGES)
    events = events_of(recorder, transport)
    assert kinds(events) == ["llm.request", "llm.response"]
    assert events[1]["data"]["error"] == "ConnectionError"
    assert events[1]["data"]["body_sha256"] == content_sha256(b"")
    assert PROMPT.encode() not in transport.wire


def test_stream_cut_midway(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    llm = ScriptedLLM(script=[ANSWER], fail_stream_after_first_chunk=True)
    with pytest.raises(ConnectionError):
        for _ in llm.stream_chat(MESSAGES):
            pass
    events = events_of(recorder, transport)
    assert kinds(events) == ["llm.request", "llm.response"]
    assert events[1]["data"]["error"] == "ConnectionError"
    assert events[1]["data"]["stream"] is True
    assert recorder.stats.unmatched_ends == 0


async def test_llm_calling_itself_is_declared_once(
    recorder: UndeniaRecorder, transport: MemoryTransport
) -> None:
    llm = DelegatingLLM(script=[ANSWER, ConnectionError("down")])
    await llm.achat(MESSAGES)
    with pytest.raises(ConnectionError):
        await llm.achat(MESSAGES)
    events = events_of(recorder, transport)
    assert kinds(events) == ["llm.request", "llm.response"] * 2
    assert events[0]["data"]["request_id"].startswith("DelegatingLLM.achat-")
    assert events[3]["data"]["error"] == "ConnectionError"
    stats = recorder.stats
    assert stats.nested_skipped == 2
    assert stats.unmatched_ends == 0
    assert stats.llm_calls == 2


async def test_stream_delegating_from_its_generator_is_declared_once(
    recorder: UndeniaRecorder, transport: MemoryTransport
) -> None:
    llm = LazyDelegatingLLM(script=[ANSWER])
    chunks = [c async for c in await llm.astream_chat(MESSAGES)]
    assert chunks[-1].message.content == ANSWER
    events = events_of(recorder, transport)
    assert kinds(events) == ["llm.request", "llm.response"]
    assert events[0]["data"]["request_id"].startswith("LazyDelegatingLLM.astream_chat-")
    assert events[1]["data"]["stream"] is True
    assert recorder.stats.nested_skipped == 1
    assert recorder._same_call == {}


async def test_concurrent_streams_of_one_llm_are_all_declared(
    recorder: UndeniaRecorder, transport: MemoryTransport
) -> None:
    llm = ScriptedLLM(script=[ANSWER, ANSWER])
    first, second = await asyncio.gather(
        llm.astream_chat([ChatMessage(role="user", content="one")]),
        llm.astream_chat([ChatMessage(role="user", content="two")]),
    )
    async for _ in first:
        pass
    async for _ in second:
        pass
    events = events_of(recorder, transport)
    assert kinds(events).count("llm.request") == 2
    assert kinds(events).count("llm.response") == 2
    assert recorder.stats.nested_skipped == 0


def test_two_llms_nested_are_both_declared(
    recorder: UndeniaRecorder, transport: MemoryTransport
) -> None:
    class Router(ScriptedLLM):
        """An LLM that asks another LLM first (a router, a judge...)."""

        inner: Any = None

        @llm_chat_callback()
        def chat(self, messages: Any, **kwargs: Any) -> Any:
            self.inner.chat(messages)
            return self._response(self._next())

    inner = ScriptedLLM(script=[ANSWER], model="inner-model")
    Router(script=[ANSWER], model="outer-model", inner=inner).chat(MESSAGES)
    events = events_of(recorder, transport)
    assert [(e["kind"], e["data"]["model"]) for e in events] == [
        ("llm.request", "outer-model"),
        ("llm.request", "inner-model"),
        ("llm.response", "inner-model"),
        ("llm.response", "outer-model"),
    ]
    assert events[1]["data"]["parent_id"] == events[0]["data"]["request_id"]


# -- agents and workflows -------------------------------------------------------------


async def test_function_agent(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    llm = ScriptedLLM(script=[call("lookup_clause", clause=TOOL_ARG), ANSWER])
    result = await run(agent(llm))
    assert str(result) == ANSWER
    events = events_of(recorder, transport)
    assert kinds(events) == [
        "llm.request",
        "llm.response",
        "mcp.call",
        "mcp.result",
        "llm.request",
        "llm.response",
    ]
    assert {e["agent"]["id"] for e in events} == {"contract_agent"}
    tool_call, tool_done = events[2]["data"], events[3]["data"]
    assert tool_call["server"] == "llamaindex:local"
    assert tool_call["tool"] == "lookup_clause"
    assert tool_call["tool_call_id"] == "call_1"
    assert tool_call["call_id"] == tool_done["call_id"]
    assert tool_call["call_id"].startswith("FunctionTool.acall-")
    assert tool_call["args_sha256"] == _mapping.hash_value({"clause": TOOL_ARG})
    assert tool_done["args_sha256"] == tool_call["args_sha256"]
    assert tool_done["result_sha256"] == content_sha256(TOOL_RESULT)
    assert "tool_status" not in tool_done
    for event in events:
        assert event["data"]["llamaindex_workflow"] == "FunctionAgent"
        assert event["data"]["llamaindex_agent"] == "contract_agent"
    # llama-index-workflows 2 tags each run with an id; version 1 does not.
    assert len({e["data"].get("llamaindex_run_id") for e in events}) == 1
    # The second model call saw the tool result: its request hash covers it.
    assert events[0]["data"]["body_sha256"] != events[4]["data"]["body_sha256"]


async def test_streaming_agent(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    llm = ScriptedLLM(script=[call("lookup_clause", clause=TOOL_ARG), ANSWER])
    handler = agent(llm, streaming=True).run(user_msg=PROMPT)
    async for _ in handler.stream_events():
        pass
    await handler
    events = events_of(recorder, transport)
    responses = data(events, "llm.response")
    assert len(responses) == 2 and all(r["stream"] is True for r in responses)
    assert len(data(events, "mcp.call")) == 1


async def test_tool_that_raises(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    llm = ScriptedLLM(script=[call("broken", clause=TOOL_ARG), ANSWER])
    await run(agent(llm, tool(broken_lookup, "broken")))
    events = events_of(recorder, transport)
    [result] = data(events, "mcp.result")
    assert result["error"] == "LookupError"
    assert result["result_sha256"] == content_sha256(b"")
    assert TOOL_ARG.encode() not in transport.wire
    assert b"secret" not in transport.wire


class SoftFailTool(BaseTool):
    """A tool that reports an error in its output instead of raising."""

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(name="soft", description="Reports an error in its output.")

    def __call__(self, value: Any) -> ToolOutput:
        return ToolOutput(
            content="not found", tool_name="soft", raw_input={}, raw_output=None, is_error=True
        )


def test_tool_reporting_an_error(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    SoftFailTool()(TOOL_ARG)
    events = events_of(recorder, transport)
    [tool_call] = data(events, "mcp.call")
    [result] = data(events, "mcp.result")
    assert tool_call["args_sha256"] == _mapping.hash_value({"value": TOOL_ARG})
    assert result["tool_status"] == "error"
    assert result["result_sha256"] == content_sha256("not found")


async def test_unknown_tool_is_not_a_call(
    recorder: UndeniaRecorder, transport: MemoryTransport
) -> None:
    llm = ScriptedLLM(script=[call("no_such_tool", clause=TOOL_ARG), ANSWER])
    await run(agent(llm))
    events = events_of(recorder, transport)
    assert data(events, "mcp.call") == []
    assert len(data(events, "llm.response")) == 2


async def test_tool_with_context(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    async def remember(ctx: Context, clause: str) -> str:
        """Stores the clause in the workflow state."""
        await ctx.store.set("clause", clause)
        return TOOL_RESULT

    llm = ScriptedLLM(script=[call("remember", clause=TOOL_ARG), ANSWER])
    await run(agent(llm, FunctionTool.from_defaults(remember, name="remember")))
    [tool_call] = data(events_of(recorder, transport), "mcp.call")
    # The workflow context is not part of the arguments.
    assert tool_call["args_sha256"] == _mapping.hash_value({"clause": TOOL_ARG})


async def test_react_agent(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    thought = (
        'Thought: I need the clause.\nAction: lookup_clause\nAction Input: {"clause": "'
        + TOOL_ARG
        + '"}'
    )
    final = f"Thought: I can answer.\nAnswer: {ANSWER}"
    react = ReActAgent(
        name="react_agent",
        tools=[tool()],
        llm=ScriptedLLM(script=[thought, final]),
        streaming=False,
    )
    result = await run(react)
    assert ANSWER in str(result)
    events = events_of(recorder, transport)
    assert kinds(events).count("mcp.call") == 1
    assert {e["agent"]["id"] for e in events} == {"react_agent"}
    [tool_call] = data(events, "mcp.call")
    assert tool_call["args_sha256"] == _mapping.hash_value({"clause": TOOL_ARG})


async def test_agent_workflow_with_handoff(
    recorder: UndeniaRecorder, transport: MemoryTransport
) -> None:
    triage = agent(
        ScriptedLLM(script=[call("handoff", to_agent="contract_agent", reason="legal")]),
        tool(),
        name="triage",
        can_handoff_to=["contract_agent"],
    )
    reviewer = agent(
        ScriptedLLM(script=[call("lookup_clause", "call_2", clause=TOOL_ARG), ANSWER]), tool()
    )
    workflow = AgentWorkflow(agents=[triage, reviewer], root_agent="triage")
    await run(workflow)
    events = events_of(recorder, transport)
    by_agent = [(e["kind"], e["agent"]["id"], e["data"].get("tool") or "") for e in events]
    # The order of the steps differs between llama-index-workflows 1 and 2.
    assert sorted(by_agent) == sorted(
        [
            ("llm.request", "triage", ""),
            ("llm.response", "triage", ""),
            ("mcp.call", "triage", "handoff"),
            ("mcp.result", "triage", "handoff"),
            ("llm.request", "contract_agent", ""),
            ("llm.response", "contract_agent", ""),
            ("mcp.call", "contract_agent", "lookup_clause"),
            ("mcp.result", "contract_agent", "lookup_clause"),
            ("llm.request", "contract_agent", ""),
            ("llm.response", "contract_agent", ""),
        ]
    )
    assert {e["data"]["llamaindex_workflow"] for e in events} == {"AgentWorkflow"}
    handoff = data(events, "mcp.call")[0]
    assert handoff["args_sha256"] == _mapping.hash_value(
        {"to_agent": "contract_agent", "reason": "legal"}
    )


async def test_undenia_agent_names_the_calls(
    recorder: UndeniaRecorder, transport: MemoryTransport
) -> None:
    llm = ScriptedLLM(script=[call("lookup_clause", clause=TOOL_ARG), ANSWER])
    with undenia_agent("contract-review", "Contract review"):
        await run(agent(llm))
    events = events_of(recorder, transport)
    assert {e["agent"]["id"] for e in events} == {"contract-review"}
    assert {e["agent"]["name"] for e in events} == {"Contract review"}
    with pytest.raises(ValueError, match="agent_id"), undenia_agent(""):
        pass


async def test_custom_workflow_names_the_agent(
    recorder: UndeniaRecorder, transport: MemoryTransport
) -> None:
    class DueDiligence(Workflow):
        @step
        async def answer(self, ev: StartEvent) -> StopEvent:
            llm = ScriptedLLM(script=[ANSWER])
            response = await llm.achat([ChatMessage(role="user", content=PROMPT)])
            out = await tool().acall(clause=TOOL_ARG)
            return StopEvent(result=f"{response.message.content} {out.content}")

    await DueDiligence().run()
    events = events_of(recorder, transport)
    assert kinds(events) == ["llm.request", "llm.response", "mcp.call", "mcp.result"]
    assert {e["agent"]["id"] for e in events} == {"DueDiligence"}
    assert "tool_call_id" not in events[2]["data"]


def test_direct_tool_calls(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    fn = tool()
    assert fn.call(clause=TOOL_ARG).content == TOOL_RESULT
    assert fn(clause=TOOL_ARG).content == TOOL_RESULT
    with pytest.raises(LookupError):
        tool(broken_lookup, "broken").call(clause=TOOL_ARG)
    events = events_of(recorder, transport)
    assert kinds(events) == ["mcp.call", "mcp.result"] * 3
    assert events[0]["agent"]["id"] == "tests"
    assert "tool_call_id" not in events[0]["data"]
    assert events[5]["data"]["error"] == "LookupError"


async def test_adapted_tool_is_declared_once(
    recorder: UndeniaRecorder, transport: MemoryTransport
) -> None:
    adapted = BaseToolAsyncAdapter(tool())
    await adapted.acall(TOOL_ARG)
    events = events_of(recorder, transport)
    assert kinds(events) == ["mcp.call", "mcp.result"]
    # adapter.call, then the wrapped FunctionTool's __call__ and call
    assert recorder.stats.nested_skipped == 3


def test_with_mcp_server(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    [fn] = with_mcp_server([tool()], "contracts-mcp")
    fn.call(clause=TOOL_ARG)
    events = events_of(recorder, transport)
    assert {e["data"]["server"] for e in events} == {"contracts-mcp"}
    with pytest.raises(ValueError, match="server"):
        with_mcp_server([tool()], "")


async def test_concurrent_agents(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    agents = [
        agent(
            ScriptedLLM(script=[call("lookup_clause", f"c{i}", clause=TOOL_ARG), ANSWER]),
            name=f"agent_{i}",
        )
        for i in range(5)
    ]
    await asyncio.gather(*(run(a) for a in agents))
    events = events_of(recorder, transport)
    assert len(events) == 30
    for i in range(5):
        mine = [e for e in events if e["agent"]["id"] == f"agent_{i}"]
        assert kinds(mine) == [
            "llm.request",
            "llm.response",
            "mcp.call",
            "mcp.result",
            "llm.request",
            "llm.response",
        ]
        assert data(mine, "mcp.call")[0]["tool_call_id"] == f"c{i}"
    assert recorder.stats.unmatched_ends == 0


def test_threads(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    def work() -> None:
        ScriptedLLM(script=[ANSWER]).chat(MESSAGES)
        tool().call(clause=TOOL_ARG)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    events = events_of(recorder, transport)
    assert len(events) == 32
    assert recorder.stats.unmatched_ends == 0


# -- configuration --------------------------------------------------------------------


def test_agent_sources(factory: Any, transport: MemoryTransport) -> None:
    with pytest.raises(ValueError, match="unknown agent sources"):
        UndeniaRecorder(agent_from=["graph"])
    with pytest.raises(ValueError, match="default_agent_id"):
        UndeniaRecorder(default_agent_id="")
    with pytest.raises(ValueError, match="max_clients"):
        UndeniaRecorder(max_clients=0)
    recorder = UndeniaRecorder(client_factory=factory, agent_from=["workflow"]).attach()
    try:
        asyncio.run(run(agent(ScriptedLLM(script=[ANSWER]))))
        events = events_of(recorder, transport)
        assert {e["agent"]["id"] for e in events} == {"FunctionAgent"}
    finally:
        recorder.detach()


def test_fixed_client(transport: MemoryTransport) -> None:
    client = Client(agent_id="fixed-agent", transport=transport, flush_interval=0.01)
    recorder = UndeniaRecorder(client).attach()
    try:
        asyncio.run(run(agent(ScriptedLLM(script=[ANSWER]))))
        assert recorder.flush(5.0)
        assert {e["agent"]["id"] for e in transport.events} == {"fixed-agent"}
        assert recorder.stats.clients == 1
        assert recorder.close(1.0)
    finally:
        recorder.detach()
        client.close(1.0)


def test_endpoint_and_token(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class Captured(Client):
        def __init__(self, endpoint: Any = None, **kwargs: Any) -> None:
            seen["endpoint"] = endpoint
            seen.update(kwargs)
            super().__init__(agent_id=kwargs["agent_id"], transport=MemoryTransport())

    monkeypatch.setattr(_recorder, "Client", Captured)
    recorder = UndeniaRecorder("https://gateway.example.test", token="tok", flush_interval=0.2)
    client = recorder._client("a", "A")
    assert seen["endpoint"] == "https://gateway.example.test"
    assert seen["token"] == "tok"
    assert seen["flush_interval"] == 0.2
    assert seen["agent_name"] == "A"
    assert recorder._client("a", "A") is client
    recorder.close(1.0)


def test_recorder_from_env() -> None:
    recorder = recorder_from_env(
        {
            "UNDENIA_ENDPOINT": "https://gw.example.test",
            "UNDENIA_TOKEN": "t",
            "UNDENIA_LLAMAINDEX_AGENT_FROM": " workflow , tags ",
            "UNDENIA_LLAMAINDEX_DEFAULT_AGENT": "docs-bot",
        }
    )
    assert recorder._agent_from == ("workflow", "tags")
    assert recorder._default_agent_id == "docs-bot"
    assert recorder._endpoint == "https://gw.example.test"
    assert recorder._token == "t"
    plain = recorder_from_env({})
    assert plain._agent_from == _mapping.DEFAULT_AGENT_SOURCES
    assert plain._endpoint is None


def test_enable_and_disable(
    factory: Any, transport: MemoryTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    from undenia_llamaindex import _setup

    root = get_dispatcher()
    first = UndeniaRecorder(client_factory=factory)
    second = UndeniaRecorder(client_factory=factory)
    try:
        assert enable(first) is first
        assert enable(first) is first
        assert root.event_handlers.count(first.event_handler) == 1
        enable(second)
        assert first.event_handler not in root.event_handlers
        assert second.span_handler in root.span_handlers
        ScriptedLLM(script=[ANSWER]).chat(MESSAGES)
        assert second.flush(5.0)
        assert len(transport.events) == 2
    finally:
        disable()
    assert second.event_handler not in root.event_handlers
    assert second.span_handler not in root.span_handlers
    disable()  # a second call is harmless
    monkeypatch.setattr(_setup, "_default", None)
    monkeypatch.setattr(_setup, "recorder_from_env", lambda: first)
    assert undenia_llamaindex.default_recorder() is first
    assert undenia_llamaindex.default_recorder() is first
    try:
        assert enable() is first
    finally:
        disable()


def test_attach_to_a_child_dispatcher(factory: Any, transport: MemoryTransport) -> None:
    child = get_dispatcher("llama_index.core.llms.callbacks")
    recorder = UndeniaRecorder(client_factory=factory).attach(child)
    try:
        ScriptedLLM(script=[ANSWER]).chat(MESSAGES)
        assert kinds(events_of(recorder, transport)) == ["llm.request", "llm.response"]
    finally:
        recorder.detach()
    assert recorder.event_handler not in child.event_handlers


def test_max_clients(factory: Any, transport: MemoryTransport) -> None:
    recorder = UndeniaRecorder(client_factory=factory, max_clients=1).attach()
    try:
        for name in ("one", "two", "three"):
            with undenia_agent(name):
                ScriptedLLM(script=[ANSWER]).chat(MESSAGES)
        deadline = time.monotonic() + 5
        while recorder.stats.sent < 6 and time.monotonic() < deadline:
            time.sleep(0.02)
        stats = recorder.stats
        assert stats.clients == 1
        assert stats.sent == 6
        assert {e["agent"]["id"] for e in transport.events} == {"one", "two", "three"}
    finally:
        recorder.detach()
        recorder.close(1.0)


# -- bounds and odd sequences ---------------------------------------------------------


def test_pending_and_spans_are_bounded(
    recorder: UndeniaRecorder, transport: MemoryTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_recorder, "MAX_PENDING", 2)
    monkeypatch.setattr(_recorder, "MAX_SPANS", 3)
    llm = ScriptedLLM(script=[ANSWER] * 4)
    # Started, never read (each with its own messages: not the same call).
    streams = [llm.stream_chat([MESSAGES[0], ChatMessage(content=str(i))]) for i in range(4)]
    for i in range(5):
        recorder.span_enter(
            f"Outer.step-{i}", cast(Any, SimpleNamespace(arguments={})), None, None, None
        )
    stats = recorder.stats
    assert stats.pending_evicted == 2
    assert stats.spans_evicted == 2
    for stream in streams:
        list(stream)
    assert recorder.stats.unmatched_ends == 2
    with recorder._lock:
        for i in range(4):
            recorder._skip(f"s{i}")
        assert len(recorder._skipped) == 2


def test_end_without_start(recorder: UndeniaRecorder) -> None:
    recorder.span_exit("FunctionTool.call-00000000-0000-0000-0000-000000000000", None)
    recorder.span_drop("unknown-span", RuntimeError("x"))
    recorder.handle_event(
        SimpleNamespace(class_name=lambda: "LLMChatEndEvent", span_id="nope", messages=[])
    )
    recorder.handle_event(
        SimpleNamespace(class_name=lambda: "ExceptionEvent", span_id="nope", exception=None)
    )
    recorder.handle_event(SimpleNamespace(class_name=lambda: "SpanDropEvent", span_id="nope"))
    assert recorder.stats.unmatched_ends == 1
    assert recorder.stats.errors == 0
    assert recorder._llm_error("nope", None) is False
    assert recorder.stats.unmatched_ends == 2


def test_llm_without_span(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    from llama_index.core.instrumentation.events.llm import LLMChatEndEvent, LLMChatStartEvent

    messages = list(MESSAGES)
    start = LLMChatStartEvent(
        messages=messages, additional_kwargs={}, model_dict={"model": "m"}, span_id=None
    )
    end = LLMChatEndEvent(messages=messages, response=None, span_id=None)
    recorder.handle_event(start)
    recorder.handle_event(end)
    events = events_of(recorder, transport)
    assert kinds(events) == ["llm.request", "llm.response"]
    assert events[0]["data"]["request_id"] == start.id_
    assert events[0]["data"]["provider"] == "unknown"
    assert events[1]["data"]["body_sha256"] == content_sha256(b"")


# -- failure isolation ----------------------------------------------------------------


class SlowTransport:
    def send(self, batch: list[bytes]) -> None:
        time.sleep(2.0)


class FailingTransport:
    def send(self, batch: list[bytes]) -> None:
        raise TransportError("down", retryable=False)


def test_slow_undenia_does_not_slow_llamaindex() -> None:
    def make(agent_id: str, agent_name: str) -> Client:
        return Client(agent_id=agent_id, transport=SlowTransport(), flush_interval=0.01)

    recorder = UndeniaRecorder(client_factory=make).attach()
    try:
        started = time.monotonic()
        for _ in range(20):
            ScriptedLLM(script=[ANSWER]).chat(MESSAGES)
            tool().call(clause=TOOL_ARG)
        asyncio.run(
            run(agent(ScriptedLLM(script=[call("lookup_clause", clause=TOOL_ARG), ANSWER])))
        )
        assert time.monotonic() - started < 1.5
    finally:
        recorder.detach()


def test_broken_mapping_never_reaches_llamaindex(
    recorder: UndeniaRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    recorder._on_error = seen.append

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(PROMPT)

    monkeypatch.setattr(_recorder, "request_body", boom)
    monkeypatch.setattr(_recorder, "response_body", boom)
    monkeypatch.setattr(_recorder, "tool_args", boom)
    monkeypatch.setattr(_recorder, "tool_result", boom)
    monkeypatch.setattr(_recorder, "span_method", boom)
    assert ScriptedLLM(script=[ANSWER]).chat(MESSAGES).message.content == ANSWER
    assert tool().call(clause=TOOL_ARG).content == TOOL_RESULT
    result = asyncio.run(
        run(agent(ScriptedLLM(script=[call("lookup_clause", clause=TOOL_ARG), ANSWER])))
    )
    assert str(result) == ANSWER
    stats = recorder.stats
    assert stats.errors > 0
    assert stats.last_error == "llama-index-instrumentation-undenia: RuntimeError"
    assert seen and all(PROMPT not in m for m in seen)


def test_broken_on_error_is_ignored(
    recorder: UndeniaRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    def bad(message: str) -> None:
        raise RuntimeError("callback broke")

    recorder._on_error = bad
    monkeypatch.setattr(_recorder, "hash_value", lambda value: 1 / 0)
    assert ScriptedLLM(script=[ANSWER]).chat(MESSAGES).message.content == ANSWER
    assert recorder.stats.errors >= 1


def test_span_exit_and_drop_errors_are_counted(
    recorder: UndeniaRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recorder, "_tool_end", lambda *a: 1 / 0)
    monkeypatch.setattr(recorder, "_tool_error", lambda *a: 1 / 0)
    tool().call(clause=TOOL_ARG)
    with pytest.raises(LookupError):
        tool(broken_lookup, "broken").call(clause=TOOL_ARG)
    assert recorder.stats.errors == 2


def test_lost_events_are_reported(factory: Any) -> None:
    transport = MemoryTransport()

    def make(agent_id: str, agent_name: str) -> Client:
        if agent_id == "lossy":
            return Client(
                agent_id=agent_id, transport=FailingTransport(), flush_interval=0.01, max_retries=0
            )
        return Client(agent_id=agent_id, transport=transport, flush_interval=0.01)

    recorder = UndeniaRecorder(client_factory=make).attach()
    try:
        with undenia_agent("lossy"):
            ScriptedLLM(script=[ANSWER]).chat(MESSAGES)
        recorder.flush(2.0)
        with undenia_agent("ok"):
            ScriptedLLM(script=[ANSWER]).chat(MESSAGES)
        assert recorder.flush(2.0)
        assert transport.events[0]["data"]["connector_dropped"] == 2
        assert recorder.stats.dropped_after_retries == 2
    finally:
        recorder.detach()
        recorder.close(1.0)


def test_close_keeps_counters(recorder: UndeniaRecorder, transport: MemoryTransport) -> None:
    ScriptedLLM(script=[ANSWER]).chat(MESSAGES)
    assert recorder.close(2.0)
    assert recorder.stats.sent == 2
    ScriptedLLM(script=[ANSWER]).chat(MESSAGES)  # new clients after close
    assert recorder.flush(2.0)
    assert recorder.stats.sent == 4


def test_handler_class_names(recorder: UndeniaRecorder) -> None:
    assert recorder.event_handler.class_name() == "UndeniaEventHandler"
    assert recorder.span_handler.class_name() == "UndeniaSpanHandler"
    assert recorder.span_handler.open_spans == {}
    cast(Any, recorder).attach()  # attaching twice is a no-op
    assert get_dispatcher().event_handlers.count(recorder.event_handler) == 1
