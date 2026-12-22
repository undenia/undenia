# SPDX-License-Identifier: Apache-2.0
"""The mapping, on hook arguments captured from real Hermes releases (content replaced)."""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
from undenia.client import content_sha256, sanitize_data

from hermes_undenia import (
    LOCAL_SERVER,
    DeclaredEvent,
    api_error_event,
    api_request_event,
    api_response_event,
    auxiliary_request_event,
    auxiliary_response_event,
    resolve_agent,
    tool_call_event,
    tool_result_event,
    tool_server,
)
from hermes_undenia._mapping import MAX_AGENT_ID_BYTES, _host, _time, to_jsonable

from .conftest import FIXTURE_FILES, load_fixture

EMPTY_SHA = content_sha256(b"")
BUILDERS: dict[str, Callable[..., DeclaredEvent]] = {
    "pre_api_request": api_request_event,
    "post_api_request": api_response_event,
    "api_request_error": api_error_event,
    "pre_tool_call": tool_call_event,
    "post_tool_call": tool_result_event,
}


def _calls(path: Path, scenario: str) -> list[tuple[str, dict[str, Any]]]:
    fixture = load_fixture(path)
    return [(c["hook"], c["kwargs"]) for c in fixture["scenarios"][scenario]]


def _events(path: Path, scenario: str) -> list[DeclaredEvent]:
    version = load_fixture(path)["hermes_version"]
    out = []
    for hook, kwargs in _calls(path, scenario):
        builder = BUILDERS.get(hook)
        if builder is not None:
            out.append(builder(kwargs, hermes_version=version))
    return out


@pytest.fixture(params=FIXTURE_FILES, ids=lambda p: p.stem)
def fixture_path(request: pytest.FixtureRequest) -> Path:
    path: Path = request.param
    return path


def test_fixtures_cover_the_supported_range() -> None:
    versions = {load_fixture(p)["hermes_version"] for p in FIXTURE_FILES}
    assert {"0.16.0", "0.19.0"} <= versions
    assert any(v.startswith("1.") for v in versions)


def test_model_call(fixture_path: Path) -> None:
    request, response = _events(fixture_path, "model_call")
    assert request.kind == "llm.request"
    assert response.kind == "llm.response"
    for event in (request, response):
        assert event.data["provider"] == "custom"
        assert event.data["model"] == "fake-model"
        assert event.data["api_mode"] == "chat_completions"
        assert event.data["api_host"].startswith("127.0.0.1:")
        assert event.data["platform"] == "cli"
        assert event.data["via"]["name"] == "hermes-agent"
        assert "source" not in event.data
        assert event.data["session_id"]
    assert request.data["request_id"] == response.data["request_id"]
    assert request.data["request_id"].endswith(":api:1")
    assert request.data["tokens_in"] == 0 and request.data["tokens_out"] == 0
    assert request.data["body_sha256"] != EMPTY_SHA
    assert request.data["message_count"] >= 1
    assert response.data["tokens_in"] == 11 and response.data["tokens_out"] == 7
    assert response.data["finish_reason"] == "stop"
    assert response.data["body_sha256"] != EMPTY_SHA
    assert response.data["started_at"] <= response.data["ended_at"]
    assert isinstance(response.data["duration_ms"], int)
    assert "error" not in response.data


def test_tool_call(fixture_path: Path) -> None:
    events = _events(fixture_path, "tool_call")
    kinds = [e.kind for e in events]
    assert kinds == [
        "llm.request",
        "llm.response",
        "mcp.call",
        "mcp.result",
        "llm.request",
        "llm.response",
    ]
    first_response, call, result = events[1], events[2], events[3]
    assert first_response.data["finish_reason"] == "tool_calls"
    assert first_response.data["tool_call_count"] == 1
    assert call.data["server"] == LOCAL_SERVER
    assert call.data["tool"] == "read_file"
    assert call.data["call_id"] == "call_fake_1" == result.data["call_id"]
    assert call.data["args_sha256"] == result.data["args_sha256"]
    assert call.data["args_sha256"] == content_sha256({"path": "/workspace/example.txt"})
    assert call.data["api_request_id"] == first_response.data["request_id"]
    assert result.data["status"] == "ok"
    assert "error" not in result.data
    assert result.data["result_sha256"] != EMPTY_SHA
    assert isinstance(result.data["duration_ms"], int)
    assert events[4].data["request_id"].endswith(":api:2")


def test_failed_tool_call(fixture_path: Path) -> None:
    result = _events(fixture_path, "tool_call_failed")[3]
    assert result.kind == "mcp.result"
    assert result.data["status"] == "error"
    assert result.data["error"] == "tool_error"
    assert "error_message" not in result.data


def test_failed_model_call(fixture_path: Path) -> None:
    request, failure = _events(fixture_path, "model_call_failed")
    assert failure.kind == "llm.response"
    assert failure.data["request_id"] == request.data["request_id"]
    assert failure.data["error"] == "BadRequestError"
    assert failure.data["error_code"] == "400"
    assert failure.data["error_reason"] == "format_error"
    assert failure.data["retryable"] is False
    assert failure.data["body_sha256"] == EMPTY_SHA
    assert failure.data["tokens_out"] == 0


def test_events_are_sendable_and_small(fixture_path: Path) -> None:
    fixture = load_fixture(fixture_path)
    for scenario in fixture["scenarios"]:
        for event in _events(fixture_path, scenario):
            clean = sanitize_data(event.data)
            assert "truncated" not in clean
            assert len(repr(clean)) < 4096


def test_request_body_falls_back_to_messages() -> None:
    messages = [{"role": "user", "content": "x"}]
    event = api_request_event({"request_messages": messages})
    assert event.data["body_sha256"] == content_sha256(messages)
    assert event.data["provider"] == "unknown" and event.data["model"] == "unknown"
    assert event.data["request_id"] == "hermes:api:0"


def test_request_id_fallback_uses_turn_and_count() -> None:
    event = api_request_event({"turn_id": "t1", "api_call_count": 3})
    assert event.data["request_id"] == "t1:api:3"
    assert api_request_event({}).data["body_sha256"] == EMPTY_SHA


def test_response_without_envelope_hashes_the_message() -> None:
    message = {"content": "hello", "tool_calls": []}
    event = api_response_event(
        {
            "assistant_message": message,
            "usage": {"prompt_tokens": 4, "completion_tokens": 2, "reasoning_tokens": 1},
            "response_model": "other-model",
            "model": "m",
            "api_duration": 0.25,
        }
    )
    assert event.data["body_sha256"] == content_sha256(message)
    assert event.data["tokens_in"] == 4 and event.data["tokens_out"] == 2
    assert event.data["reasoning_tokens"] == 1
    assert event.data["response_model"] == "other-model"
    assert event.data["duration_ms"] == 250


def test_response_usage_from_envelope() -> None:
    event = api_response_event(
        {"response": {"usage": {"input_tokens": 9, "output_tokens": 3}}, "usage": None}
    )
    assert (event.data["tokens_in"], event.data["tokens_out"]) == (9, 3)


@pytest.mark.parametrize(
    ("error", "status", "expected"),
    [
        ({"type": "RateLimitError", "message": "secret"}, 429, ("RateLimitError", "429")),
        (ValueError("secret"), None, ("ValueError", None)),
        ("Timeout", True, ("Timeout", None)),
        ("a long message that may quote the prompt " * 3, None, ("Error", None)),
        (None, 500, ("Error", "500")),
    ],
)
def test_error_members(error: object, status: object, expected: tuple[str, str | None]) -> None:
    event = api_error_event({"error": error, "status_code": status})
    assert event.data["error"] == expected[0]
    assert event.data.get("error_code") == expected[1]
    assert "secret" not in repr(event.data)


def test_auxiliary_calls() -> None:
    base = {
        "aux_task": "title_generation",
        "api_request_id": "aux-1",
        "retry_count": 1,
        "provider": "custom",
        "model": "m",
        "request": {"body": {"messages": []}},
    }
    request = auxiliary_request_event(base)
    assert request.kind == "llm.request"
    assert request.data["auxiliary"] is True
    assert request.data["aux_task"] == "title_generation"
    assert request.data["retry_count"] == 1
    ok = auxiliary_response_event(
        {**base, "usage": {"input_tokens": 1, "output_tokens": 2}, "error": None}
    )
    assert ok.data["tokens_out"] == 2 and "error" not in ok.data
    streamed = auxiliary_response_event({**base, "streaming": True, "response": None})
    assert streamed.data["stream"] is True
    failed = auxiliary_response_event(
        {**base, "error": "APIError: quoted secret prompt", "error_type": "APIError"}
    )
    assert failed.data["error"] == "APIError"
    assert "secret" not in repr(failed.data)
    assert failed.data["auxiliary"] is True


@pytest.mark.parametrize(
    ("name", "toolset", "expected"),
    [
        ("mcp__github__create_issue", None, ("github", "create_issue")),
        ("mcp__fs__read__deep", "mcp-fs", ("fs", "read__deep")),
        ("mcp__broken", "mcp-broken", ("broken", "mcp__broken")),
        ("search", "mcp-docs", ("docs", "search")),
        ("terminal", "terminal", (LOCAL_SERVER, "terminal")),
        ("x", "mcp-", (LOCAL_SERVER, "x")),
    ],
)
def test_tool_server(name: str, toolset: str | None, expected: tuple[str, str]) -> None:
    assert tool_server(name, toolset) == expected


def test_tool_events_for_mcp_and_missing_ids() -> None:
    kwargs: dict[str, Any] = {
        "tool_name": "mcp__github__create_issue",
        "args": {"title": "t"},
        "turn_id": "turn-1",
    }
    call = tool_call_event(kwargs, toolset="mcp-github")
    result = tool_result_event({**kwargs, "result": None, "status": "blocked"})
    assert call.data["server"] == "github" and call.data["tool"] == "create_issue"
    assert call.data["toolset"] == "mcp-github"
    assert call.data["call_id"] == result.data["call_id"]
    assert call.data["call_id"].startswith("turn-1:mcp__github__create_issue:")
    assert result.data["result_missing"] is True
    assert result.data["result_sha256"] == EMPTY_SHA
    assert result.data["error"] == "blocked"
    no_args = tool_call_event({"tool_name": "todo"})
    assert no_args.data["args_sha256"] == content_sha256({})
    assert no_args.data["call_id"].startswith("hermes:todo:")


def test_cancelled_tool_call() -> None:
    result = tool_result_event(
        {
            "tool_name": "terminal",
            "tool_call_id": "c1",
            "result": '{"error": "interrupted"}',
            "status": "cancelled",
            "error_type": "user_interrupt",
            "error_message": "the user typed something private",
            "cancellation": {"issuer": "user", "phase": "in_flight"},
        }
    )
    assert result.data["error"] == "user_interrupt"
    assert result.data["cancellation_issuer"] == "user"
    assert result.data["cancellation_phase"] == "in_flight"
    assert "private" not in repr(result.data)


@pytest.mark.parametrize(
    ("profile", "agent_id", "expected"),
    [
        ("coder", None, ("coder", "Hermes Agent (coder)")),
        ("default", None, ("hermes", "Hermes Agent (default)")),
        ("custom", None, ("hermes", "Hermes Agent (custom)")),
        (None, None, ("hermes", "Hermes Agent")),
        ("coder", "billing-bot", ("billing-bot", "Hermes Agent (coder)")),
    ],
)
def test_resolve_agent(
    profile: str | None, agent_id: str | None, expected: tuple[str, str]
) -> None:
    assert resolve_agent(profile, agent_id) == expected


def test_resolve_agent_cuts_long_names() -> None:
    agent_id, _ = resolve_agent("é" * 400)
    assert len(agent_id.encode()) <= MAX_AGENT_ID_BYTES


def test_host_and_time_helpers() -> None:
    assert _host("https://user:pw@api.example.com/v1?key=x") == "api.example.com"
    assert _host("api.example.com:8443/v1") == "api.example.com:8443"
    assert _host("http://[::1") is None
    assert _host("http://") is None
    assert _host(None) is None
    assert _time(1.0e30) is None
    assert _time(True) is None
    assert (_time(1797946611.5) or "").startswith("2026-12-22T")


@dataclasses.dataclass
class _Obj:
    content: str
    _private: str = "hidden"


class _Dump:
    def model_dump(self, mode: str) -> Mapping[str, Any]:
        return {"mode": mode}


class _BadDump:
    def model_dump(self, mode: str) -> Mapping[str, Any]:
        raise RuntimeError("nope")

    def __str__(self) -> str:
        return "bad-dump"


def test_to_jsonable() -> None:
    assert to_jsonable(_Obj("x")) == {"content": "x"}
    assert to_jsonable(_Dump()) == {"mode": "json"}
    assert to_jsonable(_BadDump()) == "bad-dump"
    assert to_jsonable(b"ab") == content_sha256(b"ab")
    assert to_jsonable(math.inf) == "inf"
    assert to_jsonable((1, 2.5)) == [1, 2.5]
    deep: Any = []
    for _ in range(60):
        deep = [deep]
    assert "<nested too deeply>" in repr(to_jsonable(deep))
