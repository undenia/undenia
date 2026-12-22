# SPDX-License-Identifier: Apache-2.0
"""Strict mode: calls declared before they run, blocked when Undenia cannot record them."""

from __future__ import annotations

import threading
import time
from collections import Counter
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from undenia.client import Client, TransportError, content_sha256

from crewai_undenia import listener_from_env
from crewai_undenia._strict import Predeclared, send_before

from .conftest import MemoryTransport, wait_for
from .fake_provider import ANSWER_TEXT, TOOL_ARG_TEXT, FakeProvider, fake_provider
from .test_integration import RESULT_MARK, _assert_no_content, _crew, _word_count_tool


@pytest.fixture(scope="module")
def provider() -> Iterator[FakeProvider]:
    with fake_provider() as p:
        yield p


class GatedTransport(MemoryTransport):
    """Undenia that is up, down, or refuses some kinds of events only."""

    def __init__(self) -> None:
        super().__init__()
        self.down = False
        self.refuse: set[str] = set()
        self.delay = 0.0

    def send(self, batch: list[bytes]) -> None:
        if self.delay:
            time.sleep(self.delay)
        if self.down or any(k.encode() in line for line in batch for k in self.refuse):
            raise TransportError("Undenia unreachable", retryable=False)
        super().send(batch)


@pytest.fixture
def gated() -> GatedTransport:
    return GatedTransport()


@pytest.fixture
def strict_listener(make_listener: Any, gated: GatedTransport) -> Iterator[Any]:
    clients: list[Client] = []

    def factory(agent_id: str, agent_name: str) -> Client:
        client = Client(
            agent_id=agent_id,
            agent_name=agent_name,
            transport=gated,
            flush_interval=0.01,
            max_retries=0,
        )
        clients.append(client)
        return client

    yield lambda **kw: make_listener(client_factory=factory, strict=True, **kw)
    for client in clients:
        client.close(timeout=1.0)


def _counted_tool(ran: list[str]) -> Any:
    from crewai.tools import tool

    @tool("word_count")  # type: ignore[untyped-decorator]
    def word_count(text: str) -> str:
        """Count the words in a text."""
        ran.append(text)
        return f"{RESULT_MARK} {len(text.split())} words"

    return word_count


def _settled(listener: Any, transport: MemoryTransport, count: int) -> list[dict[str, Any]]:
    listener.flush(timeout=10.0)
    assert wait_for(lambda: len(transport.events) >= count, timeout=10.0), transport.events
    time.sleep(0.2)
    return transport.events


# -- a real crew ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("stream", [False, True])
def test_strict_records_each_call_once(
    provider: FakeProvider, strict_listener: Any, gated: GatedTransport, stream: bool
) -> None:
    listener = strict_listener()
    before = len(provider.requests)
    result = _crew(provider, stream=stream).kickoff()
    assert ANSWER_TEXT in str(result)
    events = _settled(listener, gated, 6)
    assert len(provider.requests) - before == 2
    kinds = Counter(e["kind"] for e in events)
    assert kinds == {"llm.request": 2, "llm.response": 2, "mcp.call": 1, "mcp.result": 1}
    requests = [e["data"] for e in events if e["kind"] == "llm.request"]
    responses = [e["data"] for e in events if e["kind"] == "llm.response"]
    assert all(r["declared_before_call"] is True for r in requests + responses)
    assert {r["request_id"] for r in requests} == {r["request_id"] for r in responses}
    for response in responses:
        assert response["crewai_call_id"] != response["request_id"]
        assert response["request_body_sha256"] != content_sha256(b"")
    call = next(e["data"] for e in events if e["kind"] == "mcp.call")
    res = next(e["data"] for e in events if e["kind"] == "mcp.result")
    assert call["call_id"] == res["call_id"]
    assert (call["server"], call["tool"]) == ("crewai:local", "word_count")
    assert call["args_sha256"] == res["args_sha256"] == content_sha256({"text": TOOL_ARG_TEXT})
    assert res["result_sha256"] == content_sha256(f"{RESULT_MARK} 4 words")
    # Each request is in the chain before its response.
    order = [e["data"].get("request_id") or e["data"].get("call_id") for e in events]
    for rid in {r["request_id"] for r in requests} | {call["call_id"]}:
        assert order.count(rid) == 2
    assert [e["kind"] for e in events].index("mcp.call") < [e["kind"] for e in events].index(
        "mcp.result"
    )
    assert {e["agent"]["id"] for e in events} == {"audit-crew/Researcher"}
    assert {e["data"]["task"] for e in events} == {"count-task"}
    stats = listener.stats
    assert (stats.strict_declared, stats.strict_refused, stats.errors) == (3, 0, 0)
    _assert_no_content(gated)


@pytest.mark.integration
def test_strict_blocks_every_call_when_undenia_is_down(
    provider: FakeProvider, strict_listener: Any, gated: GatedTransport
) -> None:
    gated.down = True
    ran: list[str] = []
    listener = strict_listener()
    before = len(provider.requests)
    with pytest.raises(ValueError, match="blocked"):  # CrewAI's own error (LLMCallBlockedError)
        _crew(provider, tools=[_counted_tool(ran)]).kickoff()
    assert len(provider.requests) == before  # no model call reached the provider
    assert ran == []
    assert listener.stats.strict_refused >= 1
    assert listener.stats.strict_declared == 0


@pytest.mark.integration
def test_strict_blocks_a_tool_it_cannot_record(
    provider: FakeProvider, strict_listener: Any, gated: GatedTransport
) -> None:
    gated.refuse = {'"mcp.call"'}
    ran: list[str] = []
    listener = strict_listener()
    result = _crew(provider, tools=[_counted_tool(ran)]).kickoff()
    assert ANSWER_TEXT in str(result)  # the agent was told that the tool was blocked
    assert ran == []
    assert listener.stats.strict_refused == 1
    assert listener.stats.strict_declared == 2


@pytest.mark.integration
def test_strict_timeout_refuses_a_slow_undenia(
    provider: FakeProvider, strict_listener: Any, gated: GatedTransport
) -> None:
    gated.delay = 1.0
    listener = strict_listener(strict_timeout=0.2)
    began = time.monotonic()
    with pytest.raises(ValueError, match="blocked"):
        _crew(provider).kickoff()
    assert time.monotonic() - began < 10
    assert listener.stats.strict_refused >= 1


@pytest.mark.integration
def test_strict_direct_llm_call(
    provider: FakeProvider, strict_listener: Any, gated: GatedTransport
) -> None:
    from crewai import LLM

    listener = strict_listener()
    llm = LLM(model="openai/gpt-fake", base_url=provider.base_url, api_key="test-key-not-real")
    assert ANSWER_TEXT in str(llm.call("PROMPT-MARK-7731 direct"))
    events = _settled(listener, gated, 2)
    assert [e["kind"] for e in events] == ["llm.request", "llm.response"]
    assert events[0]["data"]["request_id"] == events[1]["data"]["request_id"]
    assert events[0]["agent"]["id"] == "crewai"
    gated.down = True
    before = len(provider.requests)
    with pytest.raises(ValueError, match="blocked"):
        llm.call("PROMPT-MARK-7731 direct")
    assert len(provider.requests) == before


@pytest.mark.integration
def test_strict_leaves_litellm_calls_alone(
    provider: FakeProvider, strict_listener: Any, gated: GatedTransport
) -> None:
    listener = strict_listener(llm_events="never")
    _crew(provider, tools=[_word_count_tool()]).kickoff()
    events = _settled(listener, gated, 2)
    assert [e["kind"] for e in events] == ["mcp.call", "mcp.result"]
    assert listener.stats.strict_declared == 1


@pytest.mark.integration
def test_disabled_strict_listener_lets_calls_run(
    provider: FakeProvider, strict_listener: Any, gated: GatedTransport
) -> None:
    from crewai.hooks import get_before_llm_call_hooks, get_before_tool_call_hooks

    listener = strict_listener()
    assert listener.strict
    assert listener._strict_llm_hook in get_before_llm_call_hooks()
    listener.disable()
    assert listener._strict_llm_hook not in get_before_llm_call_hooks()
    assert listener._strict_tool_hook not in get_before_tool_call_hooks()
    gated.down = True
    assert ANSWER_TEXT in str(_crew(provider).kickoff())
    listener.enable()
    listener.enable()  # registered once
    assert get_before_llm_call_hooks().count(listener._strict_llm_hook) == 1


# -- the hooks on their own ----------------------------------------------------------------


def _llm_ctx(**extra: Any) -> SimpleNamespace:
    llm = SimpleNamespace(model="m", provider="openai", base_url="http://127.0.0.1:9/v1")
    agent = SimpleNamespace(id="a-1", role="Writer", crew=None)
    task = SimpleNamespace(id="t-1", name="the-task")
    crew = SimpleNamespace(name="crew-x")
    fields: dict[str, Any] = {
        "llm": llm,
        "messages": [{"role": "user", "content": "PROMPT-MARK-7731"}],
        "agent": agent,
        "task": task,
        "crew": crew,
    }
    fields.update(extra)
    return SimpleNamespace(**fields)


def test_hook_declares_with_hashes_only(strict_listener: Any, gated: GatedTransport) -> None:
    listener = strict_listener()
    assert listener._strict_llm_hook(_llm_ctx()) is None
    tool_ctx = SimpleNamespace(
        tool_name="word_count",
        tool_input={"text": TOOL_ARG_TEXT},
        agent=SimpleNamespace(id="a-1", role="Writer", tools=[]),
        task=None,
        crew=None,
    )
    assert listener._strict_tool_hook(tool_ctx) is None
    request, call = gated.events
    assert request["kind"] == "llm.request"
    assert request["agent"]["id"] == "crew-x/Writer"
    assert request["data"]["task"] == "the-task"
    assert request["data"]["declared_before_call"] is True
    assert request["data"]["api_host"] == "127.0.0.1:9"
    assert call["kind"] == "mcp.call"
    assert call["data"]["args_sha256"] == content_sha256({"text": TOOL_ARG_TEXT})
    assert "PROMPT-MARK" not in gated.raw
    assert TOOL_ARG_TEXT not in gated.raw


def test_hook_binds_crewai_call_id_and_runs_once_per_call(
    strict_listener: Any, gated: GatedTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    from crewai_undenia import _listener

    listener = strict_listener()
    ids: list[str | None] = [None, "crewai-call-1", "crewai-call-1", "crewai-call-2"]
    monkeypatch.setattr(_listener, "_crewai_call_id", lambda: ids.pop(0))
    assert listener._strict_llm_hook(_llm_ctx()) is None  # in the executor: no call id yet
    assert listener._strict_llm_hook(_llm_ctx()) is None  # in LLM.call: bound, not resent
    assert listener._strict_llm_hook(_llm_ctx()) is None  # same call again: not resent
    assert listener._strict_llm_hook(_llm_ctx()) is None  # another direct call: sent
    assert len(gated.events) == 2
    assert gated.events[1]["data"]["request_id"] == "crewai-call-2"
    # The listener finds both calls by CrewAI's id and declares only their responses.
    for call_id in ("crewai-call-1", "crewai-call-2"):
        listener._on_llm_started({"provider": "openai"}, {"call_id": call_id, "messages": "x"})
        listener._on_llm_completed({"provider": "openai"}, {"call_id": call_id, "response": "y"})
    listener.flush(timeout=5.0)
    assert wait_for(lambda: len(gated.events) == 4)
    responses = [e["data"] for e in gated.events[2:]]
    assert [r["request_id"] for r in responses] == [
        gated.events[0]["data"]["request_id"],
        "crewai-call-2",
    ]
    assert responses[0]["crewai_call_id"] == "crewai-call-1"
    assert "crewai_call_id" not in responses[1]


def test_hook_fails_closed_on_connector_error(
    strict_listener: Any, gated: GatedTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    errors: list[str] = []
    listener = strict_listener(on_error=errors.append)

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(listener, "_hook_context", broken)
    assert listener._strict_llm_hook(_llm_ctx()) is False
    assert listener._strict_tool_hook(SimpleNamespace(tool_name="t")) is False
    assert listener.stats.strict_refused == 2
    assert errors == ["crewai-undenia: strict: RuntimeError"] * 2
    assert gated.events == []


def test_inactive_listener_never_blocks(strict_listener: Any, gated: GatedTransport) -> None:
    gated.down = True
    listener = strict_listener()
    listener._active = False
    assert listener._strict_llm_hook(_llm_ctx()) is None


def test_undeclared_calls_are_recorded_whole(strict_listener: Any, gated: GatedTransport) -> None:
    listener = strict_listener()
    listener._on_llm_started({}, {"call_id": "c9", "messages": "x"})
    listener._on_llm_completed({}, {"call_id": "c9", "response": "y"})
    listener._on_tool_started({}, {"event_id": "e9", "tool_name": "t"})
    listener._on_tool_finished({}, {"started_event_id": "e9", "tool_name": "t", "output": "o"})
    listener.flush(timeout=5.0)
    assert wait_for(lambda: len(gated.events) == 4)
    assert [e["kind"] for e in gated.events] == [
        "llm.request",
        "llm.response",
        "mcp.call",
        "mcp.result",
    ]


def test_strict_configuration(make_listener: Any) -> None:
    from crewai.events import crewai_event_bus

    with pytest.raises(ValueError, match="strict_timeout"):
        make_listener(strict=True, strict_timeout=0)
    with pytest.raises(ValueError, match="strict_timeout"):
        make_listener(strict_timeout=61)
    with crewai_event_bus.scoped_handlers():
        listener = listener_from_env(
            {"UNDENIA_CREWAI_STRICT": " TRUE ", "UNDENIA_CREWAI_STRICT_TIMEOUT": "0.5"}
        )
        assert listener.strict
        assert listener._strict_timeout == 0.5
        listener.disable()
        off = listener_from_env({"UNDENIA_CREWAI_STRICT": "no"})
        assert not off.strict
        assert off._strict_timeout == 2.0
        off.disable()


# -- helpers -------------------------------------------------------------------------------


class _Sender:
    def __init__(self, outcome: Any, delay: float = 0.0) -> None:
        self.outcome = outcome
        self.delay = delay

    def send_now(self, kind: str, data: Any) -> bool:
        if self.delay:
            time.sleep(self.delay)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return bool(self.outcome)


def test_send_before() -> None:
    assert send_before(_Sender(True), "llm.request", {}, 1.0) is True
    assert send_before(_Sender(False), "llm.request", {}, 1.0) is False
    assert send_before(_Sender(RuntimeError("x")), "llm.request", {}, 1.0) is False
    began = time.monotonic()
    assert send_before(_Sender(True, delay=2.0), "llm.request", {}, 0.1) is False
    assert time.monotonic() - began < 1.0


def test_predeclared_takes_each_token_once() -> None:
    p = Predeclared(size=3)
    p.add("t1")
    p.add("t2", "c2")
    assert p.bind("t1", "c1") is True
    assert p.bind("t1", "c-other") is False  # already bound
    assert p.bind("missing", "c") is False
    assert p.has_call("c1")
    # A token bound to a call id is taken by that id only.
    assert p.take(None, ["t1"]) is None
    assert p.take("c1", []) == "t1"
    assert p.take("c1", []) is None
    p.add("t3")
    assert p.take("unknown", [None, "nope", "t3"]) == "t3"
    assert p.take(None, ["t3"]) is None
    for i in range(5):
        p.add(f"x{i}", f"cx{i}")
    assert len(p) == 3
    assert not p.has_call("cx0")
    assert p.take("cx4", []) == "x4"


def test_predeclared_is_thread_safe() -> None:
    p = Predeclared()
    tokens = [f"t{i}" for i in range(2000)]
    for t in tokens:
        p.add(t)
    taken: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        for t in tokens:
            got = p.take(None, [t])
            if got:
                with lock:
                    taken.append(got)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert sorted(taken) == sorted(tokens)
