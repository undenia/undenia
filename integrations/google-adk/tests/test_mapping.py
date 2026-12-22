# SPDX-License-Identifier: Apache-2.0
"""The mapping, on callback arguments recorded from real ADK releases."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from undenia.client import content_sha256

from google_adk_undenia import (
    LOCAL_SERVER,
    CallContext,
    UndeniaPlugin,
    content_hash,
    context_of,
    model_error_event,
    request_event,
    response_event,
    tool_call_event,
    tool_identity,
    tool_result_event,
)
from google_adk_undenia._mapping import (
    agent_identity,
    api_host,
    cut,
    error_fields,
    provider_for,
    to_jsonable,
)

from .conftest import MemoryTransport
from .recorded import VERSIONS, RecordedContext, recorded_tool, records, replay

EMPTY_SHA = content_sha256(b"")


def run_scenario(plugin: UndeniaPlugin, version: str, scenario: str) -> None:
    asyncio.run(replay(plugin, records(version, scenario)))
    assert plugin.flush(2.0)


def kinds(transport: MemoryTransport) -> list[str]:
    return [e["kind"] for e in transport.events]


def test_three_versions_recorded() -> None:
    assert {"1.9.0", "1.40.0", "2.17.1"} <= set(VERSIONS)


@pytest.mark.parametrize("version", VERSIONS)
def test_model_call(version: str, plugin: UndeniaPlugin, transport: MemoryTransport) -> None:
    recs = records(version, "model_call")
    run_scenario(plugin, version, "model_call")
    request, response = transport.events
    assert (request["kind"], response["kind"]) == ("llm.request", "llm.response")
    assert request["agent"] == {
        "id": "weather_app/weather_agent",
        "name": "Google ADK agent weather_agent (app weather_app)",
    }
    req, resp = request["data"], response["data"]
    assert req["provider"] == "google"
    assert req["model"] == "gemini-2.5-flash"
    assert req["request_id"] == resp["request_id"]
    assert req["request_id"].startswith("adk-")
    assert req["body_sha256"] == content_hash(recs[0]["llm_request"])
    assert resp["body_sha256"] == content_hash(recs[1]["llm_response"])
    assert req["message_count"] == 1
    assert (req["tokens_in"], req["tokens_out"]) == (0, 0)
    assert (resp["tokens_in"], resp["tokens_out"]) == (11, 3)
    assert resp["cache_read_tokens"] == 2
    assert resp["reasoning_tokens"] == 1
    assert req["via"]["name"] == "google-adk"
    assert "source" not in req and "source" not in resp
    assert req["app_name"] == "weather_app"
    assert req["adk_agent"] == "weather_agent"
    assert req["invocation_id"] == recs[0]["context"]["invocation_id"]
    session = recs[0]["context"]["_invocation_context"]["session"]["id"]
    assert req["session_sha256"] == content_sha256(session)
    assert req["user_sha256"] == content_sha256("user-1")
    assert "user-1" not in transport.raw.decode()
    assert resp["duration_ms"] >= 0
    assert "streaming" not in req


@pytest.mark.parametrize("version", VERSIONS)
def test_streamed_model_call_with_tool(
    version: str, plugin: UndeniaPlugin, transport: MemoryTransport
) -> None:
    recs = records(version, "streamed_model_call_with_tool")
    run_scenario(plugin, version, "streamed_model_call_with_tool")
    assert kinds(transport) == [
        "llm.request",
        "llm.response",
        "mcp.call",
        "mcp.result",
        "llm.request",
        "llm.response",
    ]
    events = [e["data"] for e in transport.events]
    assert events[0]["streaming"] == "sse"
    assert events[1]["tool_call_count"] == 1
    call, result = events[2], events[3]
    before_tool = next(r for r in recs if r["callback"] == "before_tool")
    after_tool = next(r for r in recs if r["callback"] == "after_tool")
    assert call["server"] == LOCAL_SERVER
    assert call["tool"] == "get_weather"
    assert call["tool_type"] == "FunctionTool"
    assert call["call_id"] == before_tool["context"]["function_call_id"]
    assert call["call_id"].startswith("adk-")
    assert result["call_id"] == call["call_id"]
    assert call["args_sha256"] == content_hash(before_tool["tool_args"])
    assert result["args_sha256"] == call["args_sha256"]
    assert result["result_sha256"] == content_hash(after_tool["result"])
    assert result["status"] == "ok"
    final = events[5]
    # The final response is the aggregated one, after the streamed chunks.
    last = [r for r in recs if r["callback"] == "after_model"][-1]
    assert final["body_sha256"] == content_hash(last["llm_response"])
    assert final["chunks"] == 2
    assert events[4]["request_id"] == final["request_id"] != events[0]["request_id"]
    assert plugin.stats.model_chunks >= 2


@pytest.mark.parametrize("version", VERSIONS)
def test_failed_model_call(version: str, plugin: UndeniaPlugin, transport: MemoryTransport) -> None:
    run_scenario(plugin, version, "failed_model_call")
    request, response = (e["data"] for e in transport.events)
    assert response["request_id"] == request["request_id"]
    assert response["error"] == "ClientError"
    assert response["error_code"] == 400
    assert response["error_status"] == "INVALID_ARGUMENT"
    assert response["body_sha256"] == EMPTY_SHA
    assert request["model"] == "gemini-fail-model"
    assert plugin.stats.model_errors == 1


@pytest.mark.parametrize("version", VERSIONS)
def test_tool_call(version: str, plugin: UndeniaPlugin, transport: MemoryTransport) -> None:
    run_scenario(plugin, version, "tool_call")
    assert kinds(transport) == [
        "llm.request",
        "llm.response",
        "mcp.call",
        "mcp.result",
        "llm.request",
        "llm.response",
    ]
    result = transport.events[3]["data"]
    assert result["status"] == "ok"
    assert result["duration_ms"] >= 0
    stats = plugin.stats
    assert (stats.model_calls, stats.model_responses, stats.tool_calls, stats.tool_results) == (
        2,
        2,
        1,
        1,
    )
    assert stats.unmatched == 0


@pytest.mark.parametrize("version", VERSIONS)
def test_failed_tool_call(version: str, plugin: UndeniaPlugin, transport: MemoryTransport) -> None:
    run_scenario(plugin, version, "failed_tool_call")
    assert kinds(transport) == ["llm.request", "llm.response", "mcp.call", "mcp.result"]
    call, result = transport.events[2]["data"], transport.events[3]["data"]
    assert result["call_id"] == call["call_id"]
    assert result["status"] == "error"
    assert result["error"] == "RuntimeError"
    assert result["result_sha256"] == EMPTY_SHA
    assert "result_missing" not in result


def test_hash_of_recorded_dict_equals_hash_of_adk_object() -> None:
    """A fixture hashes like the pydantic object it was dumped from (current ADK)."""
    import importlib.metadata

    from google.adk.models.llm_request import LlmRequest
    from google.adk.models.llm_response import LlmResponse

    installed = importlib.metadata.version("google-adk")
    if installed not in VERSIONS:
        pytest.skip(f"no fixture recorded with google-adk {installed}")
    recs = records(installed, "tool_call")
    for r in recs:
        if r["callback"] == "before_model":
            obj: Any = LlmRequest.model_validate(r["llm_request"])
            assert content_hash(obj) == content_hash(r["llm_request"])
        elif r["callback"] == "after_model":
            obj = LlmResponse.model_validate(r["llm_response"])
            assert content_hash(obj) == content_hash(r["llm_response"])


# -- unit tests of the pure functions ------------------------------------------------


@pytest.mark.parametrize(
    ("model", "provider"),
    [
        ("gemini-2.5-flash", "google"),
        ("models/gemini-2.0-pro", "google"),
        ("projects/p/locations/l/endpoints/e", "google"),
        ("gemma-3", "google"),
        ("openai/gpt-4o", "openai"),
        ("anthropic/claude-sonnet", "anthropic"),
        ("claude-3-7-sonnet@20250219", "anthropic"),
        ("my-model", "unknown"),
        (None, "unknown"),
        ("", "unknown"),
    ],
)
def test_provider_for(model: str | None, provider: str) -> None:
    assert provider_for(model) == provider


def test_provider_vertex(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "TRUE")
    assert provider_for("gemini-2.5-pro") == "google-vertex"


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://user:pw@mcp.example.com:8443/path?token=x", "mcp.example.com:8443"),
        ("http://localhost/sse", "localhost"),
        ("mcp.example.com", "mcp.example.com"),
        ("http://[::1", None),
        ("", None),
        (None, None),
        (42, None),
    ],
)
def test_api_host(url: object, host: str | None) -> None:
    assert api_host(url) == host


class _Params:
    def __init__(self, **kw: Any) -> None:
        self.__dict__.update(kw)


class McpTool:
    def __init__(self, name: str, params: object) -> None:
        self.name = name
        self._mcp_session_manager = _Params(_connection_params=params)


def test_tool_identity_mcp_http() -> None:
    tool = McpTool("search", _Params(url="https://mcp.example.com/mcp?key=secret"))
    ident = tool_identity(tool)
    assert ident.server == "mcp:mcp.example.com"
    assert (ident.tool, ident.tool_type) == ("search", "McpTool")


def test_tool_identity_mcp_stdio() -> None:
    stdio = _Params(server_params=_Params(command="/home/alice/bin/fs-server", args=["/secret"]))
    assert tool_identity(McpTool("read", stdio)).server == "mcp:stdio:fs-server"
    windows = _Params(command="C:\\Users\\bob\\srv.exe")
    assert tool_identity(McpTool("read", windows)).server == "mcp:stdio:srv.exe"
    assert tool_identity(McpTool("read", _Params())).server == "mcp:unknown"


def test_tool_identity_local_and_odd() -> None:
    tool = recorded_tool({"name": "get_weather", "class": "FunctionTool", "is_long_running": True})
    ident = tool_identity(tool)
    assert ident.server == LOCAL_SERVER
    assert ident.long_running
    assert tool_identity({"name": "x"}).tool_type == "unknown"
    assert tool_identity(object()).tool == "unknown"


def test_long_running_marked() -> None:
    tool = recorded_tool(
        {"name": "approve", "class": "LongRunningFunctionTool", "is_long_running": True}
    )
    event = tool_call_event(CallContext(), tool_identity(tool), {}, call_id="c1")
    assert event.data["long_running"] is True


def test_error_fields() -> None:
    class APIError(Exception):
        code = 503
        status = "UNAVAILABLE"

    assert error_fields(APIError("the prompt was: hello")) == {
        "error": "APIError",
        "error_code": 503,
        "error_status": "UNAVAILABLE",
    }

    class OddError(Exception):
        code = True
        status = "NOT_A_KNOWN_STATUS"

    assert error_fields(OddError()) == {"error": "OddError"}
    assert error_fields(asyncio.CancelledError())["cancelled"] is True
    assert error_fields(None) == {}


def test_response_labels_and_refusals() -> None:
    cc = CallContext(app_name="a", agent_name="b", streaming="sse")
    response = {
        "content": {"parts": [{"text": "x"}, {"function_call": {"name": "f"}}]},
        "finish_reason": "SAFETY",
        "error_code": "SAFETY",
        "error_message": "the prompt quoted here",
        "model_version": "gemini-2.5-flash-002",
        "interrupted": True,
    }
    data = response_event(cc, response, request_id="r", model="gemini-2.5-flash").data
    assert data["error"] == "model_error"
    assert data["error_code"] == "SAFETY"
    assert data["finish_reason"] == "SAFETY"
    assert data["response_model"] == "gemini-2.5-flash-002"
    assert data["interrupted"] is True
    assert data["streaming"] == "sse"
    assert data["tool_call_count"] == 1
    assert "the prompt quoted here" not in str(data)
    for odd in ("a sentence with spaces", "LOOKS_LIKE_A_LABEL", 7, 1000, "", object()):
        data = response_event(cc, {"error_code": odd}, request_id="r", model=None).data
        assert data["error_code"] == "other", odd
    numeric = {"error_code": 429, "finish_reason": "503"}
    data = response_event(cc, numeric, request_id="r", model=None).data
    assert (data["error_code"], data["finish_reason"]) == ("429", "503")
    assert response_event(cc, {}, request_id="r", model=None).data["tokens_in"] == 0


def test_finish_reason_enum() -> None:
    from google.genai import types

    response = {"finish_reason": types.FinishReason.MAX_TOKENS}
    data = response_event(CallContext(), response, request_id="r", model="m").data
    assert data["finish_reason"] == "MAX_TOKENS"


def test_model_error_event_counts_chunks() -> None:
    event = model_error_event(
        CallContext(), asyncio.CancelledError(), request_id="r", model="m", chunks=3, duration_ms=-5
    )
    assert event.data["chunks"] == 3
    assert event.data["duration_ms"] == 0
    assert event.data["cancelled"] is True


def test_request_event_counts_tools() -> None:
    request = {
        "model": "gemini-2.5-flash",
        "contents": [{}, {}],
        "config": {"tools": [{"function_declarations": [{}, {}]}, {"google_search": {}}]},
    }
    data = request_event(CallContext(), request, request_id="r").data
    assert data["message_count"] == 2
    assert data["tool_count"] == 3


def test_tool_result_missing_marked() -> None:
    ident = tool_identity(recorded_tool({"name": "t", "class": "FunctionTool"}))
    data = tool_result_event(
        CallContext(), ident, call_id="c", args_sha256=EMPTY_SHA, result=None, status="ok"
    ).data
    assert data["result_missing"] is True
    assert data["result_sha256"] == EMPTY_SHA


def test_context_of_variants() -> None:
    ctx = RecordedContext(
        agent_name="a",
        session={"id": "s", "app_name": "app", "user_id": "u"},
    )
    cc = context_of(ctx)
    assert (cc.app_name, cc.session_id, cc.user_id, cc.invocation_id) == ("app", "s", "u", None)

    class Mode:
        value = "none"

    inv = {"run_config": {"streaming_mode": Mode()}, "invocation_id": "e-1"}
    cc = context_of(RecordedContext(_invocation_context=inv))
    assert cc.streaming is None
    assert cc.invocation_id == "e-1"

    class Broken:
        @property
        def agent_name(self) -> str:
            raise RuntimeError("no")

    assert context_of(Broken()).agent_name is None


def test_agent_identity() -> None:
    cc = CallContext(app_name="app", agent_name="root")
    assert agent_identity(cc, "{app}/{agent}", "agent")[0] == "app/root"
    assert agent_identity(cc, "{agent}", "agent")[0] == "root"
    assert agent_identity(cc, "{nope}", "agent")[0] == "app/root"
    assert agent_identity(CallContext(), "{agent}", "fallback")[0] == "fallback"
    long = CallContext(app_name="a" * 400, agent_name="b")
    assert len(agent_identity(long, "{app}/{agent}", "x")[0].encode()) == 256


def test_to_jsonable_edges() -> None:
    class Dumps:
        def model_dump(self, **kw: Any) -> dict[str, Any]:
            return {"k": b"bytes"}

    class Fails:
        def model_dump(self, **kw: Any) -> dict[str, Any]:
            raise ValueError("no")

        def __str__(self) -> str:
            return "fails"

    assert to_jsonable(Dumps()) == {"k": content_sha256(b"bytes")}
    assert to_jsonable(Fails()) == "fails"
    assert to_jsonable(float("nan")) == "nan"
    assert to_jsonable({1: (1, 2)}) == {"1": [1, 2]}
    nested: Any = []
    for _ in range(60):
        nested = [nested]
    assert "<nested too deeply>" in str(to_jsonable(nested))
    assert content_hash("text") == content_sha256("text")
    assert content_hash(None) == EMPTY_SHA


def test_cut_keeps_utf8() -> None:
    assert cut("é" * 10, 5) == "éé"
    assert cut("abc", 5) == "abc"
