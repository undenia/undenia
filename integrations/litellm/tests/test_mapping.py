# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import datetime as dt
import json
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from undenia.client import content_sha256, sanitize_data

from undenia_litellm import build_events, resolve_agent
from undenia_litellm._mapping import to_jsonable

from .payloads import KEY_HASH, completion, mcp

SECRETS = (
    "payroll file",
    "salaries",
    "SECRET-IN-URL",
    "alice@example.com",
    "203.0.113.7",
    "curl/8",
    KEY_HASH[:16],
    "alice;5000",
    "/srv/hr",
    "temperature",
)


def _wire(events: list[Any]) -> str:
    return json.dumps([sanitize_data(e.data) for e in events])


def test_completion_maps_to_request_and_response() -> None:
    kwargs = {"messages": [{"role": "user", "content": "the payroll file is in /srv/hr"}]}
    req, resp = build_events(completion(), kwargs, None, litellm_version="1.114.2")
    assert (req.kind, resp.kind) == ("llm.request", "llm.response")
    for event in (req, resp):
        assert event.data["provider"] == "openai"
        assert event.data["model"] == "gpt-5-mini"
        assert event.data["request_id"] == "call-chatcmpl-7f1d2c"
        assert event.data["response_id"] == "chatcmpl-7f1d2c"
        assert event.data["api_host"] == "api.openai.com"
        assert event.data["trace_id"] == "trace-1"
        assert event.data["model_group"] == "fast"
        assert event.data["call_type"] == "acompletion"
        assert event.data["stream"] is False
        assert event.data["cache_hit"] is False
        assert event.data["via"] == {"name": "litellm", "version": "1.114.2"}
        assert event.data["started_at"] == "2026-12-23T04:26:40.250000000Z"
        assert event.data["ended_at"] == "2026-12-23T04:26:41.500000000Z"
    assert req.data["body_sha256"] == content_sha256(kwargs["messages"])
    assert req.data["tokens_in"] == 12 and req.data["tokens_out"] == 0
    assert resp.data["tokens_in"] == 12 and resp.data["tokens_out"] == 34
    assert resp.data["body_sha256"] == content_sha256(completion()["response"])
    assert "error" not in resp.data


def test_no_content_or_personal_data_is_copied() -> None:
    events = build_events(completion(), {}, None)
    events += build_events(mcp(), {}, None)
    wire = _wire(events)
    for secret in SECRETS:
        assert secret not in wire, secret


def test_request_hash_prefers_original_kwargs_over_redacted_payload() -> None:
    redacted = completion(messages=[{"role": "user", "content": "redacted-by-litellm"}])
    original = [{"role": "user", "content": "real prompt"}]
    req, _ = build_events(redacted, {"messages": original}, None)
    assert req.data["body_sha256"] == content_sha256(original)
    synthesized = [{"role": "user", "content": "embed me"}]
    req, _ = build_events(redacted, {"input": ["embed me"], "messages": synthesized}, None)
    assert req.data["body_sha256"] == content_sha256(["embed me"])
    req, _ = build_events(redacted, {"prompt": "complete me", "messages": synthesized}, None)
    assert req.data["body_sha256"] == content_sha256("complete me")
    req, _ = build_events(redacted, {}, None)
    assert req.data["body_sha256"] == content_sha256(redacted["messages"])


def test_response_hash_uses_response_object() -> None:
    class Response:
        def model_dump(self, mode: str) -> dict[str, Any]:
            assert mode == "json"
            return {"id": "x", "choices": [{"message": {"content": "hi"}}], "p": 0.5}

    _, resp = build_events(completion(), {}, Response())
    assert resp.data["body_sha256"] == content_sha256(
        {"id": "x", "choices": [{"message": {"content": "hi"}}], "p": 0.5}
    )


def test_failure_carries_error_class_and_code_only() -> None:
    payload = completion(
        completion_tokens=0,
        error_information={
            "error_class": "RateLimitError",
            "error_code": 429,
            "error_message": "quota for alice@example.com exceeded",
            "traceback": "Traceback ... payroll file",
        },
    )
    _, resp = build_events(payload, {}, None, failed=True)
    assert resp.data["error"] == "RateLimitError"
    assert resp.data["error_code"] == "429"
    assert resp.data["tokens_out"] == 0
    assert resp.data["body_sha256"] == content_sha256(b"")
    assert "alice" not in json.dumps(resp.data)


def test_failure_without_error_information_uses_exception_class() -> None:
    _, resp = build_events(
        completion(error_information=None), {}, None, failed=True, exception=TimeoutError("payroll")
    )
    assert resp.data["error"] == "TimeoutError"
    _, resp = build_events(completion(), {}, None, failed=True)
    assert resp.data["error"] == "Error"


def test_mcp_tool_call() -> None:
    call, result = build_events(mcp(), {}, None)
    meta = mcp()["metadata"]["mcp_tool_call_metadata"]
    assert (call.kind, result.kind) == ("mcp.call", "mcp.result")
    for event in (call, result):
        assert event.data["server"] == "filesystem"
        assert event.data["tool"] == "read_file"
        assert event.data["call_id"] == "call-mcp-call-1"
        assert event.data["args_sha256"] == content_sha256(meta["arguments"])
    assert result.data["result_sha256"] == content_sha256(meta["result"])
    assert "result_missing" not in result.data


def test_mcp_without_result_and_server_name() -> None:
    payload = mcp()
    meta = payload["metadata"]["mcp_tool_call_metadata"]
    del meta["result"], meta["mcp_server_name"]
    _, result = build_events(payload, {}, None)
    assert result.data["server"] == "filesystem"
    assert result.data["result_missing"] is True
    assert result.data["result_sha256"] == content_sha256(b"")
    meta["namespaced_tool_name"] = None
    _, result = build_events(payload, {}, None, failed=True, exception=PermissionError())
    assert result.data["server"] == "unknown"
    assert result.data["error"] == "PermissionError"


def test_mcp_detected_by_metadata_alone() -> None:
    payload = mcp(call_type="acompletion")
    assert build_events(payload, {}, None)[0].kind == "mcp.call"


def test_call_id_prefers_litellm_call_id() -> None:
    req, _ = build_events(completion(litellm_call_id=None), {"litellm_call_id": "from-kwargs"})
    assert req.data["request_id"] == "from-kwargs"
    req, _ = build_events(completion(litellm_call_id=None))
    assert req.data["request_id"] == "chatcmpl-7f1d2c"
    assert "response_id" not in req.data


def test_missing_fields_get_safe_defaults() -> None:
    req, _ = build_events({}, {"model": "m", "litellm_params": {"custom_llm_provider": "x"}})
    assert req.data["provider"] == "x" and req.data["model"] == "m"
    assert req.data["request_id"] == ""
    assert req.data["via"] == {"name": "litellm"}
    req, _ = build_events({"prompt_tokens": -3, "api_base": "not a url", "startTime": "x"})
    assert req.data["provider"] == "unknown" and req.data["model"] == "unknown"
    assert req.data["tokens_in"] == 0
    assert req.data["api_host"] == "not a url"
    assert "started_at" not in req.data


@pytest.mark.parametrize(
    ("api_base", "host"),
    [
        ("http://localhost:4000/v1", "localhost:4000"),
        ("api.mistral.ai/v1", "api.mistral.ai"),
        ("https://user:pw@example.com/x", "example.com"),
        ("", None),
        ("http://[::1", None),
    ],
)
def test_api_host(api_base: str, host: str | None) -> None:
    req, _ = build_events(completion(api_base=api_base))
    assert req.data.get("api_host") == host


def test_time_and_token_edge_cases() -> None:
    when = dt.datetime(2026, 12, 22, 10, 0, 0)
    req, _ = build_events(completion(startTime=when, endTime=1e20, prompt_tokens=7.9))
    assert req.data["started_at"] == "2026-12-22T10:00:00.000000000Z"
    assert "ended_at" not in req.data
    assert req.data["tokens_in"] == 7
    req, _ = build_events(completion(prompt_tokens=True, completion_tokens=float("nan")))
    assert req.data["tokens_in"] == 0


def test_long_values_are_cut() -> None:
    req, _ = build_events(completion(model="m" * 1000, id="i" * 1000))
    assert len(req.data["model"]) == 256 and len(req.data["request_id"]) == 256


def test_to_jsonable_handles_odd_objects() -> None:
    class Broken:
        def model_dump(self, mode: str) -> Any:
            raise RuntimeError

        def __str__(self) -> str:
            return "broken"

    nested: Any = []
    cur = nested
    for _ in range(60):
        cur.append([])
        cur = cur[0]
    out = to_jsonable({"a": (1, 2.5, b"x"), 3: Broken(), "n": nested})
    assert out["a"][0] == 1 and out["a"][2] == content_sha256(b"x")
    assert out["3"] == "broken"
    assert "nested too deeply" in json.dumps(out)


AGENT_CASES = [
    (("key_alias",), "billing-bot", "billing-bot"),
    (("team_alias",), "finance", "billing-bot"),
    (("team_id",), "team-9", "billing-bot"),
    (("user_id",), "u-1", "billing-bot"),
    (("end_user",), "customer-42", "billing-bot"),
    (("key_hash",), completion()["metadata"]["user_api_key_hash"], None),
    (("request_metadata",), "caller-chosen", "billing-bot"),
]


@pytest.mark.parametrize(("sources", "agent_id", "name"), AGENT_CASES)
def test_resolve_agent_sources(sources: tuple[str, ...], agent_id: str, name: str | None) -> None:
    got_id, got_name = resolve_agent(completion(), {}, sources)
    assert got_id == agent_id
    assert got_name == (name or agent_id)


def test_master_key_placeholder_user_is_skipped() -> None:
    payload = completion()
    payload["metadata"]["user_api_key_alias"] = None
    payload["metadata"]["user_api_key_team_alias"] = None
    payload["metadata"]["user_api_key_user_id"] = "default_user_id"
    assert resolve_agent(payload, {})[0] == "customer-42"


def test_resolve_agent_order_and_default() -> None:
    payload = completion()
    payload["metadata"]["user_api_key_alias"] = None
    assert resolve_agent(payload, {}) == ("finance", "finance")
    assert resolve_agent({}, {}) == ("litellm", "litellm")
    assert resolve_agent({}, {}, default="proxy-eu") == ("proxy-eu", "proxy-eu")
    call_kwargs = {"litellm_params": {"metadata": {"undenia_agent_id": "sdk-agent"}}}
    assert resolve_agent({}, call_kwargs, ("request_metadata",)) == ("sdk-agent", "sdk-agent")
    long_id = "a" * 400
    assert len(resolve_agent({"end_user": long_id}, {}, ("end_user",))[0]) == 256


@settings(max_examples=200, deadline=None)  # type: ignore[untyped-decorator]
@given(  # type: ignore[untyped-decorator]
    prompt=st.text(min_size=12, max_size=200),
    answer=st.text(min_size=12, max_size=200),
    args=st.dictionaries(st.text(min_size=1, max_size=10), st.text(min_size=12, max_size=50)),
)
def test_property_no_content_leaks(prompt: str, answer: str, args: dict[str, str]) -> None:
    def wire(prompt: str, answer: str, args: dict[str, str]) -> str:
        messages = [{"role": "user", "content": prompt}]
        payload = completion(messages=messages, response={"text": answer})
        events = build_events(payload, {"messages": messages}, {"text": answer})
        tool = mcp()
        tool["metadata"]["mcp_tool_call_metadata"]["arguments"] = args
        tool["metadata"]["mcp_tool_call_metadata"]["result"] = {"text": answer}
        events += build_events(tool)
        return _wire(events)

    got = wire(prompt, answer, args)
    # Same structure with other content: a needle found there is a field name
    # or a fixed value, not leaked content.
    baseline = wire("x", "x", dict.fromkeys(args, "x"))
    for needle in [prompt, answer, *args.values()]:
        if needle not in baseline:
            assert needle not in got
