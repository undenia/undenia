# SPDX-License-Identifier: Apache-2.0
"""Mapping checks on the spans captured from real Pydantic AI releases.

Each attribute the receiver's GenAI table reads (``gateway/src/otlp/tables.rs``)
is checked on the spans Pydantic AI emits, for the lowest supported release,
the last 1.x release and the latest 2.x release. Known gaps are asserted
too, so that a Pydantic AI change shows up here first (design 0018).
"""

from __future__ import annotations

import json

import app
import fake_provider
import pytest

from spans import FIXTURES, VERSIONS, SpanData, load, vtuple

AGENT = app.AGENT_NAME


def model_calls(spans: list[SpanData]) -> list[SpanData]:
    return [s for s in spans if s.attrs.get("gen_ai.operation.name") == "chat"]


def tool_calls(spans: list[SpanData]) -> dict[str, SpanData]:
    return {s.attrs["gen_ai.tool.name"]: s for s in spans if "gen_ai.tool.name" in s.attrs}


def test_three_releases_are_covered() -> None:
    assert VERSIONS[0] == "1.0.0"
    assert any(v.startswith("1.") and v != "1.0.0" for v in VERSIONS)
    assert any(v.startswith("2.") for v in VERSIONS)


@pytest.mark.parametrize("version", VERSIONS)
def test_every_span_comes_from_pydantic_ai(version: str) -> None:
    spans = load(version)
    assert spans
    assert {s.scope for s in spans} == {"pydantic-ai"}
    assert {s.scope_version for s in spans} == {version}


@pytest.mark.parametrize("version", VERSIONS)
def test_model_calls(version: str) -> None:
    calls = model_calls(load(version))
    # Tool request + answer, streamed, failed, charge request, backup answer.
    assert len(calls) == 6
    for s in calls:
        assert s.attrs.get("gen_ai.provider.name", s.attrs.get("gen_ai.system")) == "openai"
        assert s.attrs["gen_ai.request.model"] in ("gpt-e2e", "gpt-backup", "always-fails")
    ok = [s for s in calls if not s.error]
    assert len(ok) == 5
    for s in ok:
        assert {"gen_ai.input.messages", "gen_ai.output.messages"} <= s.attrs.keys()
        assert s.attrs["gen_ai.usage.input_tokens"] > 0
        assert s.attrs["gen_ai.usage.output_tokens"] > 0
        assert s.attrs["gen_ai.response.model"] == s.attrs["gen_ai.request.model"]
        if vtuple(version) >= (1, 78):
            assert s.attrs["gen_ai.response.id"].startswith("chatcmpl-pyd-")
            assert s.attrs["gen_ai.response.finish_reasons"]
            assert s.attrs["gen_ai.conversation.id"]
    # Instructions are hashed with the request.
    assert any("gen_ai.system_instructions" in s.attrs for s in ok)
    # Streaming is not marked on the span: the receiver records it as a chat call.
    failed = [s for s in calls if s.error]
    assert [s.attrs["gen_ai.request.model"] for s in failed] == ["always-fails"]
    # Gap (Pydantic AI): a failed call carries no input messages: body_missing.
    assert "gen_ai.input.messages" not in failed[0].attrs
    assert failed[0].status_message or any(n == "exception" for n, _ in failed[0].events)


@pytest.mark.parametrize("version", VERSIONS)
def test_tool_calls(version: str) -> None:
    tools = tool_calls(load(version))
    assert set(tools) == {"lookup_invoice", "charge_card"}
    args_key, result_key = (
        ("gen_ai.tool.call.arguments", "gen_ai.tool.call.result")
        if vtuple(version) >= (2,)
        else ("tool_arguments", "tool_response")
    )
    for s in tools.values():
        assert s.attrs["gen_ai.tool.call.id"] == fake_provider.CALL_ID
        assert json.loads(s.attrs[args_key]) == fake_provider.TOOL_ARGS
        if vtuple(version) >= (1, 100):
            assert s.attrs["gen_ai.operation.name"] == "execute_tool"
    ok, failed = tools["lookup_invoice"], tools["charge_card"]
    assert not ok.error
    assert ok.attrs[result_key] == app.TOOL_RESULT
    assert failed.error
    assert result_key not in failed.attrs
    # The receiver's `error`: `error.type`, else the exception event's type.
    types = [a.get("exception.type") for n, a in failed.events if n == "exception"]
    assert types == ["RuntimeError"] or failed.status_message.startswith("RuntimeError")


@pytest.mark.parametrize("version", VERSIONS)
def test_agent_names(version: str) -> None:
    spans = load(version)
    runs = [s for s in spans if s.name in ("agent run", f"invoke_agent {AGENT}")]
    assert len(runs) == 5
    calls = [*model_calls(spans), *tool_calls(spans).values()]
    if vtuple(version) < (1, 1):
        # Gap: Pydantic AI 1.0 names the agent `agent_name` only, which the
        # receiver does not read; the helper's AgentNameProcessor fixes it.
        assert all(s.attrs["agent_name"] == AGENT for s in runs)
        assert all("gen_ai.agent.name" not in s.attrs for s in runs + calls)
        return
    assert all(s.attrs["gen_ai.agent.name"] == AGENT for s in runs)
    if vtuple(version) >= (1, 74):
        assert all(s.attrs["gen_ai.agent.name"] == AGENT for s in calls)
    else:  # pragma: no cover - no fixture between 1.1 and 1.73
        assert all("gen_ai.agent.name" not in s.attrs for s in calls)


@pytest.mark.parametrize("version", VERSIONS)
def test_fallback_attempts(version: str) -> None:
    spans = load(version)
    backup = [s for s in model_calls(spans) if s.attrs["gen_ai.request.model"] == "gpt-backup"]
    assert len(backup) == 1
    attempts = [s for s in spans if "pydantic_ai.model_request.attempt" in s.attrs]
    if vtuple(version) < (2,):
        # 1.x records only the call that answered.
        assert attempts == []
        return
    # 2.x: the failed attempt is a child of the answering `chat` span, with
    # a request model but no operation name. The receiver records it as a
    # failed model call of its own, and its parent too (design 0018,
    # test_gateway.py::test_fallback_answer_is_recorded).
    assert len(attempts) == 1
    attempt = attempts[0]
    assert attempt.parent_span_id == backup[0].span_id
    assert attempt.error
    assert attempt.attrs["gen_ai.request.model"] == "always-fails"
    assert "gen_ai.operation.name" not in attempt.attrs
    assert "gen_ai.agent.name" not in attempt.attrs


@pytest.mark.parametrize("version", VERSIONS)
def test_fixtures_hold_no_key_or_local_path(version: str) -> None:
    for path in (FIXTURES / version).glob("*.pb"):
        raw = path.read_bytes()
        for needle in (b"fixture-key", b"Bearer", b"/home/", b"/root/", b"site-packages"):
            assert needle not in raw, (path.name, needle)
