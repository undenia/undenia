# SPDX-License-Identifier: Apache-2.0
"""Real Haystack pipelines and agents against a fake OpenAI API on loopback."""

from __future__ import annotations

import asyncio
import contextlib
import runpy
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import haystack
import pytest
from haystack import Pipeline, tracing
from haystack.dataclasses import ChatMessage
from haystack.tracing import Span, Tracer

import undenia_haystack
from undenia_haystack import UndeniaTracer

from . import scenarios
from .conftest import MemoryTransport
from .fake_openai import FAKE_KEY, Handler
from .test_replay import SECRETS


def of(transport: MemoryTransport, kind: str) -> list[dict[str, Any]]:
    return [e["data"] for e in transport.events if e["kind"] == kind]


def no_leak(transport: MemoryTransport) -> None:
    for secret in (*SECRETS, FAKE_KEY):
        assert secret.encode() not in transport.raw


@pytest.mark.parametrize("streaming", [False, True])
def test_model_call(
    streaming: bool, openai_url: str, make_tracer: Any, transport: MemoryTransport
) -> None:
    tracer = make_tracer()
    answer = scenarios.ask(scenarios.rag_pipeline(openai_url, streaming=streaming))
    assert answer.startswith("ANSWER-MARK")
    assert tracer.flush()
    [request], [response] = of(transport, "llm.request"), of(transport, "llm.response")
    assert request["request_id"] == response["request_id"]
    assert response["provider"] == "openai"
    assert response["component"] == "llm"
    assert response["pipeline"] == scenarios.PIPELINE
    assert response["finish_reason"] == "stop"
    assert response["status"] == "ok"
    assert (response["tokens_in"], response["tokens_out"]) == (11, 7)
    assert response["via"]["name"] == "haystack"
    assert transport.events[0]["agent"]["id"] == scenarios.PIPELINE
    no_leak(transport)


def test_failed_model_call(openai_url: str, make_tracer: Any, transport: MemoryTransport) -> None:
    tracer = make_tracer()
    with pytest.raises(Exception, match="ERROR-MARK"):
        scenarios.ask(scenarios.rag_pipeline(openai_url, model="fails"))
    assert tracer.flush()
    [response] = of(transport, "llm.response")
    assert (response["status"], response["error"]) == ("error", "BadRequestError")
    assert response["model"] == "unknown"
    no_leak(transport)


def test_agent(openai_url: str, make_tracer: Any, transport: MemoryTransport) -> None:
    tracer = make_tracer()
    pipeline = scenarios.agent_pipeline(
        openai_url, scenarios.lookup_tool(), scenarios.broken_tool()
    )
    scenarios.ask_agent(pipeline)
    assert tracer.flush()
    assert len(of(transport, "llm.request")) == len(of(transport, "llm.response")) == 2
    results = {r["tool"]: r for r in of(transport, "mcp.result")}
    calls = {c["tool"]: c for c in of(transport, "mcp.call")}
    assert set(calls) == set(results) == {"lookup", "broken"}
    for name, call in calls.items():
        assert call["call_id"] == results[name]["call_id"]
        assert call["server"] == "haystack:local"
        assert call["tool_type"] == "Tool"
    assert calls["lookup"]["call_id"] != calls["broken"]["call_id"]
    assert results["lookup"]["status"] == "ok"
    assert results["broken"]["status"] == "error"
    assert results["broken"]["error"] == "ToolInvocationError"
    # Without a pipeline name, the agent is the component that runs it.
    assert {e["agent"]["id"] for e in transport.events} == {"desk"}
    assert len({e["data"]["trace_id"] for e in transport.events}) == 1
    no_leak(transport)


@pytest.mark.parametrize("action", ["confirm", "reject"])
def test_human_approval(
    action: str, openai_url: str, make_tracer: Any, transport: MemoryTransport
) -> None:
    human = pytest.importorskip("haystack.hooks.human_in_the_loop")

    class Desk:
        def get_user_confirmation(self, *_args: Any, **_kwargs: Any) -> Any:
            return human.ConfirmationUIResult(action=action, feedback="FEEDBACK of robert")

    strategy = human.BlockingConfirmationStrategy(
        confirmation_policy=human.AlwaysAskPolicy(), confirmation_ui=Desk()
    )
    hook = human.ConfirmationHook(confirmation_strategies={"*": strategy})
    tracer = make_tracer()
    desk = scenarios.agent(openai_url, hooks={"before_tool": [hook]})
    desk.run(messages=[ChatMessage.from_user(scenarios.PROMPT_TEXT)])
    assert tracer.flush()
    approvals = of(transport, "approval.decided")
    if not approvals:
        pytest.skip("this Haystack does not trace confirmations")
    [approval] = approvals
    assert approval["decision"] == ("approved" if action == "confirm" else "denied")
    assert approval["approver"] == "strategy:BlockingConfirmationStrategy"
    assert approval["tool"] == "lookup"
    assert len(of(transport, "mcp.call")) == (1 if action == "confirm" else 0)
    no_leak(transport)


def test_agent_alone(openai_url: str, make_tracer: Any, transport: MemoryTransport) -> None:
    tracer = make_tracer(default_agent_id="payroll")
    scenarios.agent(openai_url).run(messages=[ChatMessage.from_user(scenarios.PROMPT_TEXT)])
    assert tracer.flush()
    assert len(of(transport, "mcp.call")) == 1
    assert {e["agent"]["id"] for e in transport.events} == {"payroll"}


def test_async(openai_url: str, make_tracer: Any, transport: MemoryTransport) -> None:
    tracer = make_tracer()

    async def both() -> None:
        # Haystack 2.x has a class of its own for async pipelines.
        pipeline_class: Any = getattr(haystack, "AsyncPipeline", Pipeline)

        def build(name: str) -> Any:
            pipeline = pipeline_class(metadata={"name": name})
            pipeline.add_component("desk", scenarios.agent(openai_url))
            return pipeline

        data = {"desk": {"messages": [ChatMessage.from_user(scenarios.PROMPT_TEXT)]}}
        await asyncio.gather(*(build(n).run_async(data) for n in ("one", "two")))

    asyncio.run(both())
    assert tracer.flush()
    for name in ("one", "two"):
        mine = [e for e in transport.events if e["agent"]["id"] == name]
        assert len({e["data"]["trace_id"] for e in mine}) == 1
        assert [e["kind"] for e in mine].count("llm.response") == 2
        assert [e["kind"] for e in mine].count("mcp.result") == 1


def test_strict_accepts(openai_url: str, make_tracer: Any, transport: MemoryTransport) -> None:
    tracer = make_tracer(strict=True)
    scenarios.ask_agent(scenarios.agent_pipeline(openai_url))
    assert tracer.flush()
    assert tracer.stats.strict_declared == 3
    for before, after, key in (
        ("llm.request", "llm.response", "request_id"),
        ("mcp.call", "mcp.result", "call_id"),
    ):
        calls, results = of(transport, before), of(transport, after)
        assert [c[key] for c in calls] == [r[key] for r in results]
        assert all(e["declared_before_call"] for e in [*calls, *results])


def test_strict_refuses_model(
    openai_url: str, make_tracer: Any, transport: MemoryTransport
) -> None:
    tracer = make_tracer(strict=True)
    transport.down = True
    with pytest.raises(Exception, match="strict mode"):
        scenarios.ask(scenarios.rag_pipeline(openai_url))
    assert Handler.seen == []  # the provider was never called
    assert tracer.stats.strict_refused == 1


def test_strict_refuses_tool(openai_url: str, make_tracer: Any, transport: MemoryTransport) -> None:
    tracer = make_tracer(strict=True)
    real = transport.send

    def refuse_tools(batch: list[bytes]) -> None:
        transport.down = b'"mcp.call"' in batch[0]
        real(batch)

    transport.send = refuse_tools  # type: ignore[method-assign]
    with pytest.raises(Exception, match="strict mode"):
        scenarios.ask_agent(scenarios.agent_pipeline(openai_url))
    assert scenarios.RAN == []  # the tool never ran
    assert tracer.stats.strict_refused == 1


def test_undenia_down_changes_nothing(
    openai_url: str, make_tracer: Any, transport: MemoryTransport
) -> None:
    errors: list[str] = []
    make_tracer(on_error=errors.append)
    transport.down = True
    assert scenarios.ask_agent(scenarios.agent_pipeline(openai_url)).startswith("ANSWER-MARK")
    assert scenarios.RAN


class OtherSpan(Span):
    def __init__(self) -> None:
        self.tags: dict[str, Any] = {}

    def set_tag(self, key: str, value: Any) -> None:
        self.tags[key] = value

    def get_correlation_data_for_logs(self) -> dict[str, Any]:
        return {"other": 1}


class OtherTracer(Tracer):
    def __init__(self) -> None:
        self.spans: list[tuple[str, Span | None, OtherSpan]] = []

    @contextlib.contextmanager
    def trace(
        self,
        operation_name: str,
        tags: dict[str, Any] | None = None,
        parent_span: Span | None = None,
    ) -> Iterator[Span]:
        span = OtherSpan()
        span.set_tags(tags or {})
        self.spans.append((operation_name, parent_span, span))
        yield span

    def current_span(self) -> Span | None:
        return None


def test_enable_keeps_the_other_tracer(
    openai_url: str, factory: Any, transport: MemoryTransport
) -> None:
    other = OtherTracer()
    tracing.enable_tracing(other)
    try:
        first = undenia_haystack.enable(environ={}, client_factory=factory)
        tracer = undenia_haystack.enable(
            environ={"UNDENIA_HAYSTACK_DEFAULT_AGENT": "x"}, client_factory=factory
        )
        assert first is not tracer
        assert first.wrapped is tracer.wrapped is other
        scenarios.ask(scenarios.rag_pipeline(openai_url))
        with tracing.tracer.trace("mine") as span:
            assert isinstance(span.raw_span(), OtherSpan)
            assert span.get_correlation_data_for_logs() == {"other": 1}
        assert tracer.flush()
    finally:
        tracing.disable_tracing()
    operations = [name for name, _, _ in other.spans]
    assert operations == ["haystack.pipeline.run", *["haystack.component.run"] * 2, "mine"]
    assert isinstance(other.spans[1][1], OtherSpan)  # its own parent, not ours
    # Haystack's content tracing is off: the other tracer gets no content.
    assert "haystack.component.input" not in other.spans[2][2].tags
    assert len(of(transport, "llm.response")) == 1


def test_enable_from_the_environment() -> None:
    try:
        tracer = undenia_haystack.enable(
            environ={"UNDENIA_HAYSTACK_AGENT_FROM": "component", "UNDENIA_HAYSTACK_STRICT": "true"}
        )
        assert tracer.strict
        assert tracer._agent_from == ("component",)
        assert tracer.wrapped is None
        assert tracing.tracer.actual_tracer is tracer
        tracer.close()
    finally:
        tracing.disable_tracing()


def test_example(
    openai_url: str, make_tracer: Any, transport: MemoryTransport, monkeypatch: Any
) -> None:
    tracer = make_tracer()
    monkeypatch.setattr(undenia_haystack, "enable", lambda: tracer)
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    monkeypatch.setenv("OPENAI_BASE_URL", openai_url)
    runpy.run_path(
        str(Path(__file__).parent.parent / "examples" / "quickstart.py"), run_name="__main__"
    )
    assert of(transport, "mcp.result")
    assert {e["agent"]["id"] for e in transport.events} == {"travel-desk"}


def test_pipeline_without_calls(make_tracer: Any, transport: MemoryTransport) -> None:
    tracer: UndeniaTracer = make_tracer()
    from haystack.components.joiners import BranchJoiner

    pipeline = Pipeline()
    pipeline.add_component("join", BranchJoiner(str))
    pipeline.run({"join": {"value": "x"}})
    assert tracer.flush()
    assert transport.events == []
