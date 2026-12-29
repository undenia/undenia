# SPDX-License-Identifier: Apache-2.0
"""The filter alone, on the bodies that Open WebUI 0.14.3 hands to it.

``e2e/run.py`` checks it inside the real Open WebUI.
"""

from __future__ import annotations

import asyncio
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from undenia.client import Client, content_sha256

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import undenia_filter as uf  # noqa: E402

MODEL = {"id": "invoice-helper", "owned_by": "openai", "info": {"base_model_id": "gpt-e2e"}}
METADATA = {"chat_id": "c3c77d03", "tool_ids": ["billing", "server:mcp:my.ledger"]}
USER = {"id": "a1984aba", "email": "alice@example.com", "name": "Alice"}


class Recorder:
    """An SDK transport that keeps the events."""

    def __init__(self) -> None:
        self.raw: list[bytes] = []

    def send(self, batch: list[bytes]) -> None:
        self.raw.extend(batch)


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    recorder = Recorder()

    def client(endpoint: str | None, **options: Any) -> Client:
        if endpoint == "broken":
            raise ValueError("endpoint")
        return Client(endpoint, transport=recorder, **options)

    monkeypatch.setattr(uf, "Client", client)
    return recorder


def request() -> Any:
    return SimpleNamespace(state=SimpleNamespace())


def call(name: str, call_id: str, note: str, **more: Any) -> dict[str, Any]:
    arguments = json.dumps({"note": note})
    return {
        "type": "function_call",
        "call_id": call_id,
        "name": name,
        "arguments": arguments,
        **more,
    }


def output(call_id: str, text: str, status: str = "completed") -> dict[str, Any]:
    parts = [{"type": "input_text", "text": text}]
    return {"type": "function_call_output", "call_id": call_id, "output": parts, "status": status}


def answer(text: str, items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    usage = {"input_tokens": 33, "output_tokens": 21, "prompt_tokens": 11}
    last: dict[str, Any] = {
        "role": "assistant",
        "content": text,
        "usage": usage,
        "finish_reason": "stop",
    }
    if items:
        last["output"] = items
    return {"model": "invoice-helper", "messages": [{"role": "user", "content": "q"}, last]}


def run(filter_: uf.Filter, prompt: str, body: dict[str, Any], **extra: Any) -> None:
    async def go() -> None:
        req = request()
        hooks = {"__metadata__": METADATA, "__model__": MODEL, "__user__": USER, **extra}
        first = {"model": "invoice-helper", "messages": [{"role": "user", "content": prompt}]}
        for hook, given_ in ((filter_.inlet, first), (filter_.outlet, body)):
            before = copy.deepcopy(given_)
            assert await hook(given_, __request__=req, **hooks) is given_
            assert given_ == before, "the filter changes nothing"
            if hook == filter_.inlet:
                await filter_.request(given_, __request__=req)

    asyncio.run(go())


def events(filter_: uf.Filter, sent: Recorder) -> list[dict[str, Any]]:
    assert filter_._client is not None
    assert filter_._client.flush()
    return [json.loads(e) for e in sent.raw]


def test_an_exchange_with_tools(sent: Recorder) -> None:
    filter_ = uf.Filter()
    items = [
        call("lookup", "call_0", "x", tool_id="billing", duration=0.25),
        output("call_0", "found"),
        call("my_ledger_close", "call_1", "x"),
        output("call_1", "refused", "failed"),
        call("lookup", "call_2", "x", tool_id="billing"),
    ]
    run(filter_, "hello", answer("done", items))
    got = events(filter_, sent)
    kinds = ["llm.request", *["mcp.call", "mcp.result"] * 2, "mcp.call", "llm.response"]
    assert [e["kind"] for e in got] == kinds
    data = [e["data"] for e in got]
    assert len({d["request_id"] for d in data}) == 1
    assert {d["conversation_id"] for d in data} == {"c3c77d03"}
    assert not any("user_sha256" in d for d in data), "off by default"
    assert (data[0]["model"], data[0]["workspace_model"]) == ("gpt-e2e", "invoice-helper")
    assert data[1]["args_sha256"] == content_sha256({"note": "x"})
    assert (data[1]["server"], data[1]["toolkit"]) == ("open-webui:local", "billing")
    assert data[2]["duration_ms"] == 250
    assert data[3]["server"] == "server:mcp:my.ledger"
    assert "error" not in data[2]
    assert (data[4]["status"], data[4]["error"]) == ("error", "tool_failed")
    last = data[-1]
    assert (last["tokens_in"], last["tokens_out"], last["model_calls"]) == (33, 21, 1)
    assert last["finish_reasons"] == ["stop"]


def test_calls_seen_twice_are_declared_once(sent: Recorder) -> None:
    """An answer paused for an approval comes back with its earlier calls."""
    filter_ = uf.Filter()
    items = [call("lookup", "call_0", "x"), output("call_0", "found")]
    run(filter_, "hello", answer("", items[:1]))
    run(filter_, "hello", answer("done", items))
    kinds = [e["kind"] for e in events(filter_, sent)]
    assert (kinds.count("mcp.call"), kinds.count("mcp.result")) == (1, 1)


def test_the_user_is_hashed_when_asked(sent: Recorder) -> None:
    filter_ = uf.Filter()
    filter_.valves = uf.Filter.Valves(record_user=True, agent_id="desk")
    run(filter_, "hello", answer("done"))
    for event in events(filter_, sent):
        assert event["data"]["user_sha256"] == content_sha256("a1984aba")
        assert event["agent"]["id"] == "desk"
    assert b"alice" not in b"".join(sent.raw).lower()


def test_an_answer_without_its_request_says_so(sent: Recorder) -> None:
    filter_ = uf.Filter()
    asyncio.run(filter_.outlet({"messages": []}))
    (event,) = events(filter_, sent)
    assert event["data"]["request_missing"] is True
    assert (event["data"]["model"], event["data"]["provider"]) == ("unknown", "open-webui")


def test_a_temporary_chat_is_not_named(sent: Recorder) -> None:
    filter_ = uf.Filter()
    run(filter_, "hello", answer("done"), __metadata__={"chat_id": "local:session"})
    assert not any("conversation_id" in e["data"] for e in events(filter_, sent))


def test_new_settings_open_a_new_client(sent: Recorder) -> None:
    filter_ = uf.Filter()
    run(filter_, "one", answer("done"))
    first = filter_._client
    run(filter_, "two", answer("done"))
    assert filter_._client is first
    filter_.valves = uf.Filter.Valves(token="other")
    run(filter_, "three", answer("done"))
    assert filter_._client is not first


@pytest.mark.parametrize("body", [{}, {"messages": None}, {"messages": ["x"]}, {"messages": 3}])
def test_odd_bodies_pass(sent: Recorder, body: dict[str, Any]) -> None:
    run(uf.Filter(), "hello", body)


def test_a_wrong_setting_never_reaches_the_chat(
    sent: Recorder, caplog: pytest.LogCaptureFixture
) -> None:
    filter_ = uf.Filter()
    filter_.valves = uf.Filter.Valves(endpoint="broken", token="CANARY-token")
    run(filter_, "CANARY-prompt", answer("CANARY-answer"))
    assert sent.raw == []
    assert "Undenia filter: ValueError" in caplog.text
    assert "CANARY" not in caplog.text


TEXT = st.text(min_size=4, max_size=60).map(lambda s: f"secret {s} end")


@settings(max_examples=200)
@given(prompt=TEXT, note=TEXT, result=TEXT, final=TEXT)
def test_no_content_ever_leaves(prompt: str, note: str, result: str, final: str) -> None:
    recorder = Recorder()
    filter_ = uf.Filter()
    filter_._client = Client(transport=recorder, agent_id="open-webui")
    filter_._settings = ("", "", "open-webui")
    items = [call("lookup", "call_0", note), output("call_0", result)]
    run(filter_, prompt, answer(final, items))
    raw = b"".join(json.dumps(e).encode() for e in events(filter_, recorder)) + b"".join(
        recorder.raw
    )
    assert len(recorder.raw) == 4
    for value in (prompt, note, result, final):
        for form in (value, json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1]):
            assert form.encode("utf-8", "surrogatepass") not in raw
