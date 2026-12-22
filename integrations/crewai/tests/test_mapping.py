# SPDX-License-Identifier: Apache-2.0
"""The pure mapping, without CrewAI."""

from __future__ import annotations

import datetime as dt
import enum
from types import SimpleNamespace
from typing import Any

import pytest
from undenia.client import content_sha256

from crewai_undenia import Context, llm_events, resolve_agent, tool_events
from crewai_undenia._mapping import error_info, get, server_label, to_jsonable

CTX = Context("crew/Role", "Role", "agent-uuid", "task-uuid", "a task")
NOW = dt.datetime(2026, 12, 22, 10, 0, 0, tzinfo=dt.UTC)


def test_resolve_agent() -> None:
    assert resolve_agent("audit-crew", "Researcher") == ("audit-crew/Researcher", "Researcher")
    assert resolve_agent(None, "Researcher") == ("crewai/Researcher", "Researcher")
    assert resolve_agent("", " Researcher ", "app") == ("app/Researcher", "Researcher")
    assert resolve_agent("crew", None) == ("crewai", "crewai")
    agent_id, name = resolve_agent("c" * 300, "r" * 2000)
    assert len(agent_id.encode()) == 256
    assert len(name.encode()) == 1024


def test_server_label_keeps_no_secret() -> None:
    assert (
        server_label("https://user:pw@mcp.example.com:8443/sse?key=SECRET")
        == "mcp.example.com:8443"
    )
    assert server_label("http://") == "unknown"
    assert server_label("/usr/bin/python /srv/tools/server.py --token SECRET") == "python server.py"
    assert server_label("C:\\tools\\server.exe") == "server.exe"
    assert server_label("/venv/bin/python_/srv/mcp_server.py") == "python mcp_server.py"
    assert (
        server_label("npx -y @modelcontextprotocol/server-filesystem /data")
        == "npx server-filesystem"
    )
    assert server_label("uvx mcp-server-fetch --api-key SECRET") == "uvx mcp-server-fetch"
    assert server_label("/") == "unknown"
    assert server_label("notes") == "notes"
    assert server_label(None) == "unknown"
    assert server_label("   ") == "unknown"


@pytest.mark.parametrize(
    ("error", "name", "code"),
    [
        ("RuntimeError('secret prompt')", "RuntimeError", None),
        ("openai.BadRequestError: Error code: 400 - {...}", "openai.BadRequestError", "400"),
        ("OpenAI API call failed: Error code: 429 - {'error': 'x'}", "Error", "429"),
        ("Customer: alice", "Error", None),
        ("LLM call denied by hook: too expensive", "LLMCallDenied", None),
        ("request failed with status 503", "Error", "503"),
        (ValueError("secret"), "ValueError", None),
        ("TimeoutError", "TimeoutError", None),
    ],
)
def test_error_info(error: object, name: str, code: str | None) -> None:
    info = error_info(error)
    assert info["error"] == name
    assert info.get("error_code") == code
    assert info["error_sha256"] == content_sha256(str(error))


def test_error_info_empty() -> None:
    assert error_info(None) == {"error": "Error"}


def test_to_jsonable() -> None:
    class Color(enum.Enum):
        RED = "red"

    class Model:
        def model_dump(self, mode: str) -> dict[str, Any]:
            return {"a": 1}

    class Broken:
        def model_dump(self, mode: str) -> dict[str, Any]:
            raise RuntimeError

        def __str__(self) -> str:
            return "broken"

    deep: Any = "x"
    for _ in range(60):
        deep = [deep]
    out = to_jsonable({"e": Color.RED, "m": Model(), "b": Broken(), "raw": b"ab", "t": (1, 2.5)})
    assert out == {
        "e": "red",
        "m": {"a": 1},
        "b": "broken",
        "raw": content_sha256(b"ab"),
        "t": [1, 2.5],
    }
    assert "<nested too deeply>" in str(to_jsonable(deep))


def test_get_reads_mappings_objects_and_properties() -> None:
    class Odd:
        @property
        def boom(self) -> str:
            raise RuntimeError

    assert get({"a": 1}, "a") == 1
    assert get(SimpleNamespace(a=2), "a") == 2
    assert get(None, "a") is None
    assert get(Odd(), "boom") is None


def test_llm_pair_minimal_and_unfinished() -> None:
    start = SimpleNamespace(
        call_id="c1",
        model="m",
        messages=[{"role": "user", "content": "hi"}],
        timestamp=NOW,
        stream=True,
    )
    request, response = llm_events(
        start, None, ctx=CTX, provider="anthropic", api_base="api.example.com/v1?key=x"
    )
    assert request.kind == "llm.request" and response.kind == "llm.response"
    assert request.data["request_id"] == response.data["request_id"] == "c1"
    assert request.data["api_host"] == "api.example.com"
    assert request.data["stream"] is True
    assert request.data["started_at"] == "2026-12-22T10:00:00.000000000Z"
    assert response.data["unfinished"] is True
    assert response.data["body_sha256"] == content_sha256(b"")
    assert request.data["crewai_agent_id"] == "agent-uuid"
    assert request.data["task_id"] == "task-uuid"
    assert request.data["task"] == "a task"


def test_llm_pair_from_end_only() -> None:
    end = {
        "started_event_id": "s1",
        "model": "m",
        "response": "ok",
        "timestamp": "2026-12-22T10:00:00Z",
        "usage": {"input_tokens": 3, "output_tokens": 4},
        "finish_reason": "stop",
        "response_id": "r-1",
    }
    request, response = llm_events(None, end, ctx=CTX, crewai_version="1.15.54")
    assert request.data["request_id"] == "s1"
    assert request.data["request_missing"] is True
    assert request.data["provider"] == "unknown"
    assert (response.data["tokens_in"], response.data["tokens_out"]) == (3, 4)
    assert response.data["finish_reason"] == "stop"
    assert response.data["response_id"] == "r-1"
    assert response.data["ended_at"] == "2026-12-22T10:00:00.000000000Z"
    assert request.data["via"] == {"name": "crewai", "version": "1.15.54"}


def test_llm_pair_odd_values() -> None:
    start = {"model": "  ", "timestamp": dt.datetime(2026, 1, 1), "messages": "text"}  # naive time
    end = {
        "usage": {"prompt_tokens": True, "completion_tokens": 2.9},
        "timestamp": "not a time",
        "call_type": "<LLMCallType.LLM_CALL: 'llm_call'>",
    }
    request, response = llm_events(start, end, ctx=Context("a", "a"))
    assert request.data["request_id"] == "unknown"
    assert request.data["model"] == "unknown"
    assert "started_at" not in request.data and "ended_at" not in response.data
    assert (response.data["tokens_in"], response.data["tokens_out"]) == (0, 2)
    assert response.data["call_type"] == "llm_call"
    assert request.data["body_sha256"] == content_sha256("text")
    _, response = llm_events(start, {"usage": "nope", "response": None}, ctx=Context("a", "a"))
    assert response.data["tokens_in"] == 0


def test_tool_pair_variants() -> None:
    end = {
        "started_event_id": "s9",
        "tool_name": "t",
        "tool_args": "not json",
        "output": {"rows": 2},
        "failure": {"reason": "nothing found"},
        "run_attempts": 2,
    }
    call, result = tool_events(None, end, ctx=CTX)
    assert call.data["call_id"] == "s9"
    assert call.data["call_missing"] is True
    assert call.data["args_sha256"] == content_sha256("not json")
    assert result.data["error"] == "ToolFailure"
    assert result.data["result_sha256"] == content_sha256({"rows": 2})
    assert result.data["run_attempts"] == 2

    start = {"event_id": "e1", "tool_name": "t", "tool_args": "[1, 2]"}
    call, result = tool_events(start, None, ctx=CTX, server="notes", tool="echo")
    assert (call.data["server"], call.data["tool"]) == ("notes", "echo")
    assert call.data["args_sha256"] == content_sha256("[1, 2]")  # only JSON objects are parsed
    assert result.data["unfinished"] is True
    assert result.data["result_missing"] is True

    call, _ = tool_events({}, None, ctx=CTX, server="")
    assert (call.data["call_id"], call.data["tool"], call.data["server"]) == (
        "unknown",
        "unknown",
        "crewai:local",
    )
