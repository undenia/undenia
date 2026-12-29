# SPDX-License-Identifier: Apache-2.0
"""Real DSPy programs against a fake model server on loopback."""

from __future__ import annotations

import asyncio
import copy
import runpy
import time
from collections import Counter
from pathlib import Path
from typing import Any

import dspy
import pytest
from dspy.utils.callback import BaseCallback

import dspy_undenia
from dspy_undenia import UndeniaCallback

from . import scenarios
from .conftest import MemoryTransport
from .fake_openai import ANSWER_TEXT, ERROR_TEXT, FAKE_KEY, TOOL_ARG_VALUE, Handler

SECRETS = (
    scenarios.PROMPT_TEXT,
    scenarios.SYSTEM_TEXT,
    scenarios.RESULT_TEXT,
    scenarios.TOOL_ERROR_TEXT,
    ANSWER_TEXT,
    TOOL_ARG_VALUE,
    ERROR_TEXT,
    FAKE_KEY,
    "robert",
)


def data(transport: MemoryTransport, kind: str) -> list[dict[str, Any]]:
    return [e["data"] for e in transport.events if e["kind"] == kind]


def assert_no_leak(transport: MemoryTransport) -> None:
    for secret in SECRETS:
        assert secret.encode() not in transport.raw


def test_program(enable: Any, transport: MemoryTransport, openai_url: str) -> None:
    callback = enable()
    with dspy.context(lm=scenarios.lm(openai_url)):
        assert scenarios.ask(scenarios.PayrollReview()) == ANSWER_TEXT
    assert callback.flush()
    assert [e["kind"] for e in transport.events] == ["llm.request", "llm.response"]
    assert {e["agent"]["id"] for e in transport.events} == {"PayrollReview"}
    request, response = (e["data"] for e in transport.events)
    assert request["request_id"] == response["request_id"]
    assert request["trace_id"] == response["trace_id"] != request["parent_span_id"]
    assert request["module"] == "Predict"
    assert response["model"] == "fake-model-2026"
    assert response["requested_model"] == "gpt-4o-mini"
    assert response["provider"] == "openai-compatible"
    assert response["api"] == "chat"
    assert (response["tokens_in"], response["tokens_out"]) == (11, 7)
    assert (response["status"], response["finish_reason"]) == ("ok", "stop")
    assert response["started_at"] <= response["ended_at"]
    assert response["via"]["name"] == "dspy"
    assert response["via"]["version"] == dspy.__version__
    assert callback.stats.errors == 0
    assert_no_leak(transport)


def test_agent_with_a_tool(enable: Any, transport: MemoryTransport, openai_url: str) -> None:
    callback = enable()
    with dspy.context(lm=scenarios.lm(openai_url)):
        assert scenarios.ask(scenarios.agent()) == ANSWER_TEXT
    assert callback.flush()
    assert scenarios.RAN == [TOOL_ARG_VALUE]
    results = data(transport, "mcp.result")
    # The last one is DSPy's own tool, which ends the loop.
    assert next(r["tool"] for r in results) == "lookup"
    assert {r["tool"] for r in results[1:]} <= {"finish", "submit"}
    assert {r["server"] for r in results} == {"dspy:local"}
    assert [c["call_id"] for c in data(transport, "mcp.call")] == [r["call_id"] for r in results]
    assert len({e["data"]["trace_id"] for e in transport.events}) == 1
    assert {e["agent"]["id"] for e in transport.events} == {"ReAct"}
    assert len(data(transport, "llm.response")) == len(Handler.seen)
    assert callback.stats.errors == 0
    assert_no_leak(transport)


def test_dspy_cache(enable: Any, transport: MemoryTransport, openai_url: str) -> None:
    callback = enable()
    with dspy.context(lm=scenarios.lm(openai_url, cache=True)):
        for _ in range(2):
            scenarios.ask(scenarios.PayrollReview())
    assert callback.flush()
    assert len(Handler.seen) == 1
    first, second = data(transport, "llm.response")
    assert "cached" not in first
    assert second["cached"] is True
    assert (second["tokens_in"], second["tokens_out"]) == (0, 0)
    assert second["body_sha256"] == first["body_sha256"]


def test_failures(enable: Any, transport: MemoryTransport, openai_url: str) -> None:
    callback = enable()
    with pytest.raises(Exception, match="ERROR-MARK"):
        scenarios.lm(openai_url, model="openai/fails")("hi")
    with pytest.raises(ValueError, match="FAILURE-MARK"):
        dspy.Tool(scenarios.broken)(query=TOOL_ARG_VALUE)
    assert callback.flush()
    [answer], [result] = data(transport, "llm.response"), data(transport, "mcp.result")
    assert answer["status"] == result["status"] == "error"
    assert answer["error"] in {"BadRequestError", "LMInvalidRequestError"}
    assert answer["model"] == "fails"
    assert result["error"] == "ValueError"
    assert {e["agent"]["id"] for e in transport.events} == {"dspy"}
    assert_no_leak(transport)


def test_async_calls_in_parallel(enable: Any, transport: MemoryTransport, openai_url: str) -> None:
    callback = enable()

    async def run() -> list[Any]:
        predict = dspy.Predict("question -> answer")
        with dspy.context(lm=scenarios.lm(openai_url)):
            return list(await asyncio.gather(*(predict.acall(question=str(i)) for i in range(8))))

    assert len(asyncio.run(run())) == 8
    assert callback.flush()
    responses = data(transport, "llm.response")
    assert len({r["trace_id"] for r in responses}) == 8
    assert {r["tokens_out"] for r in responses} == {7}


def test_threads(enable: Any, transport: MemoryTransport, openai_url: str) -> None:
    callback = enable()
    with dspy.context(lm=scenarios.lm(openai_url)):
        predict = dspy.Predict("question -> answer")
        examples = [dspy.Example(question=str(i)).with_inputs("question") for i in range(12)]
        dspy.Parallel(num_threads=4, disable_progress_bar=True)([(predict, e) for e in examples])
    assert callback.flush()
    responses = data(transport, "llm.response")
    assert len(responses) == 12
    assert {r["model"] for r in responses} == {"fake-model-2026"}
    assert {r["tokens_out"] for r in responses} == {7}


def test_without_history(enable: Any, transport: MemoryTransport, openai_url: str) -> None:
    callback = enable()
    with dspy.context(lm=scenarios.lm(openai_url), disable_history=True):
        scenarios.ask(scenarios.PayrollReview())
    assert callback.flush()
    [response] = data(transport, "llm.response")
    assert response["status"] == "ok"
    assert response["model"] in {"gpt-4o-mini", "fake-model-2026"}


@pytest.mark.skipif(not hasattr(dspy, "LocalInterpreter"), reason="DSPy 3.5 and newer")
def test_tools_called_from_code(enable: Any, transport: MemoryTransport) -> None:
    callback = enable()
    tools = {"lookup": scenarios.lookup, "wrapped": dspy.Tool(scenarios.lookup, name="wrapped")}
    with dspy.LocalInterpreter(tools=tools) as interpreter:
        interpreter.execute("lookup(query='robert')\nwrapped(query='robert')")
    assert callback.flush()
    results = data(transport, "mcp.result")
    assert Counter(r["tool"] for r in results) == {"lookup": 1, "wrapped": 1}
    assert {r["status"] for r in results} == {"ok"}
    assert_no_leak(transport)


def test_undenia_down(enable: Any, transport: MemoryTransport, openai_url: str) -> None:
    transport.down = True
    enable()
    with dspy.context(lm=scenarios.lm(openai_url)):
        assert scenarios.ask(scenarios.PayrollReview()) == ANSWER_TEXT


def test_enable_keeps_other_callbacks(
    enable: Any, transport: MemoryTransport, openai_url: str
) -> None:
    class Other(BaseCallback):  # type: ignore[misc]
        seen = 0

        def on_lm_start(self, call_id: str, instance: Any, inputs: dict[str, Any]) -> None:
            Other.seen += 1

    other = Other()
    dspy.configure(callbacks=[other])
    enable()
    callback = enable()  # replaces the first one
    scenarios.lm(openai_url)("hi")
    assert callback.flush()
    assert Other.seen == 1
    assert len(data(transport, "llm.request")) == 1
    dspy_undenia.disable()
    scenarios.lm(openai_url)("hi")
    assert Other.seen == 2
    assert len(data(transport, "llm.request")) == 1
    assert dspy.settings.callbacks == [other]


def test_tools_only(enable: Any, transport: MemoryTransport, openai_url: str) -> None:
    callback = enable(models=False, agent_id="payroll")
    with dspy.context(lm=scenarios.lm(openai_url)):
        scenarios.ask(scenarios.agent())
    assert callback.flush()
    assert {e["kind"] for e in transport.events} == {"mcp.call", "mcp.result"}
    assert {e["agent"]["id"] for e in transport.events} == {"payroll"}


def test_callback_on_one_module(factory: Any, transport: MemoryTransport, openai_url: str) -> None:
    callback = UndeniaCallback(client_factory=factory)
    assert copy.deepcopy(callback) is callback
    lm = dspy.LM(
        "openai/gpt-4o-mini",
        api_base=openai_url,
        api_key=FAKE_KEY,
        model_type="chat",
        cache=False,
        callbacks=[callback],
    )
    lm.copy()("hi")
    assert callback.close()
    assert len(data(transport, "llm.response")) == 1


def test_environment(openai_url: str) -> None:
    env = {
        "UNDENIA_ENDPOINT": "https://gateway.example.com",
        "UNDENIA_TOKEN": "t",
        "UNDENIA_DSPY_AGENT_ID": "payroll",
    }
    callback = dspy_undenia.enable(environ=env)
    try:
        assert (callback._endpoint, callback._token) == ("https://gateway.example.com", "t")
        assert callback._client_for("payroll").agent["id"] == "payroll"
    finally:
        dspy_undenia.disable()


def test_bad_options() -> None:
    for options in ({"agent_id": " "}, {"max_clients": 0}):
        with pytest.raises(ValueError, match=r"agent_id|max_clients"):
            UndeniaCallback(**options)


def test_connector_errors_never_reach_the_program(factory: Any) -> None:
    seen: list[str] = []

    def on_error(message: str) -> None:
        seen.append(message)
        raise RuntimeError("broken callback")

    def broken_factory(_id: str, _name: str) -> Any:
        raise OSError("no client")

    callback = UndeniaCallback(client_factory=broken_factory, on_error=on_error)
    callback.on_lm_start("1", object(), {"prompt": "x"})
    callback.on_lm_end("1", ["y"])
    callback.on_lm_start("2", object(), None)  # type: ignore[arg-type]
    callback.on_lm_end("unknown", ["y"])
    assert seen == ["dspy-undenia: OSError", "dspy-undenia: AttributeError"]
    assert callback.stats.errors == 2


def test_clients_are_bounded(factory: Any, transport: MemoryTransport) -> None:
    callback = UndeniaCallback(client_factory=factory, max_clients=2)
    for i in range(5):
        module = type(f"Program{i}", (), {})()
        callback.on_module_start(f"m{i}", module, {})
        token = dspy.utils.callback.ACTIVE_CALL_ID.set(f"m{i}")
        callback.on_tool_start(f"t{i}", object(), {"kwargs": {}})
        dspy.utils.callback.ACTIVE_CALL_ID.reset(token)
        callback.on_tool_end(f"t{i}", "x")
        callback.on_module_end(f"m{i}", None)
    assert callback.stats.clients == 2
    assert callback.close()
    for _ in range(200):  # the evicted clients send what they hold before they close
        if len(transport.events) == 10:
            break
        time.sleep(0.01)
    assert {e["agent"]["id"] for e in transport.events} == {f"Program{i}" for i in range(5)}


def test_lost_events_are_chained(factory: Any, transport: MemoryTransport) -> None:
    callback = UndeniaCallback(client_factory=factory)
    callback._retired.dropped_queue_full = 3
    callback.on_tool_start("1", object(), {"kwargs": {}})
    callback.on_tool_end("1", None)
    assert callback.close()
    assert {e["data"]["connector_dropped"] for e in transport.events} == {3}
    assert transport.events[1]["data"]["result_missing"] is True


def test_quickstart(
    monkeypatch: Any, factory: Any, transport: MemoryTransport, openai_url: str
) -> None:
    real_enable = dspy_undenia.enable

    class LocalLM(dspy.LM):  # type: ignore[misc]
        def __init__(self, model: str, **given: Any) -> None:
            super().__init__(
                model,
                api_base=openai_url,
                api_key=FAKE_KEY,
                model_type="chat",
                cache=False,
                **given,
            )

    monkeypatch.setattr(dspy, "LM", LocalLM)
    monkeypatch.setattr(dspy_undenia, "enable", lambda: real_enable(client_factory=factory))
    path = Path(__file__).parent.parent / "examples" / "quickstart.py"
    try:
        runpy.run_path(str(path), run_name="__main__")
    finally:
        dspy_undenia.disable()
        dspy.configure(lm=None)
    assert {e["agent"]["id"] for e in transport.events} == {"TravelDesk"}
    assert "opening_hours" in {r["tool"] for r in data(transport, "mcp.result")}
