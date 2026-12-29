# SPDX-License-Identifier: Apache-2.0
"""What Dify sends, from the requests recorded by the local end-to-end run.

``plugin-requests-<version>.json``: the model calls of Dify's
OpenAI-API-compatible plugin as the provider received them through the gateway
(content replaced by ``MARK``). ``otlp-dify-<version>.json``: the OTLP requests
of Dify's OpenTelemetry trace provider (decoded, content replaced). The setup
relies on these facts; a Dify or plugin release that changes them breaks this
test before it breaks users.
"""

from __future__ import annotations

from typing import Any

CANARY_PREFIXES = ("DIFY-E2E-", "dify-e2e-end-user", "dify-e2e-conversation", "provider-key-TEST")


def _attrs(span: dict[str, Any]) -> dict[str, Any]:
    return {a["key"]: next(iter(a["value"].values()), None) for a in span.get("attributes", [])}


def _spans(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        span
        for r in requests
        for rs in r["request"].get("resourceSpans", [])
        for ss in rs.get("scopeSpans", [])
        for span in ss.get("spans", [])
    ]


def test_plugin_calls_chat_completions(plugin_requests: list[dict[str, Any]]) -> None:
    assert {r["path"] for r in plugin_requests} == {"/v1/chat/completions"}
    assert {r["body"]["model"] for r in plugin_requests} == {"gpt-e2e"}


def test_credential_validation_is_a_small_model_call(plugin_requests: list[dict[str, Any]]) -> None:
    """Saving the model in Dify makes one model call through the gateway (recorded)."""
    first = plugin_requests[0]["body"]
    assert first["max_tokens"] == 5
    assert "stream" not in first


def test_streamed_calls_ask_for_usage(plugin_requests: list[dict[str, Any]]) -> None:
    """The gateway gets token counts of streams only with ``include_usage``."""
    streamed = [r["body"] for r in plugin_requests if r["body"].get("stream")]
    assert streamed
    assert all(b["stream_options"] == {"include_usage": True} for b in streamed)
    assert all(b["tools"][0]["function"]["name"] == "echo" for b in streamed)


def test_end_user_id_travels_in_the_body(plugin_requests: list[dict[str, Any]]) -> None:
    """Dify's end-user id is sent as ``user``: inside the body, so only hashed."""
    assert any(r["body"].get("user") == "MARK" for r in plugin_requests)


def test_fixtures_hold_no_canary(
    plugin_requests: list[dict[str, Any]], otlp_requests: list[dict[str, Any]]
) -> None:
    text = repr(plugin_requests) + repr(otlp_requests)
    assert not any(prefix in text for prefix in CANARY_PREFIXES)


def test_trace_requests_are_protobuf_with_service_name(otlp_requests: list[dict[str, Any]]) -> None:
    assert {r["content_type"] for r in otlp_requests} == {"application/x-protobuf"}
    for r in otlp_requests:
        (resource,) = r["request"]["resourceSpans"]
        names = {a["key"]: a["value"] for a in resource["resource"]["attributes"]}
        assert names["service.name"] == {"stringValue": "dify-e2e-app"}


def test_llm_spans_follow_genai_chat(otlp_requests: list[dict[str, Any]]) -> None:
    llm = [_attrs(s) for s in _spans(otlp_requests) if _attrs(s).get("dify.span.kind") == "llm"]
    assert len(llm) == 2
    for a in llm:
        assert a["gen_ai.operation.name"] == "chat"
        assert a["gen_ai.request.model"] == "gpt-e2e"
        assert a["gen_ai.provider.name"].startswith("langgenius/openai_api_compatible")
        # Content the gateway hashes; usage it copies.
        assert {"gen_ai.input.messages", "gen_ai.output.messages", "input.value"} <= a.keys()
        assert "gen_ai.usage.input_tokens" in a


def test_tool_spans_follow_genai_execute_tool(otlp_requests: list[dict[str, Any]]) -> None:
    tools = [_attrs(s) for s in _spans(otlp_requests) if _attrs(s).get("dify.span.kind") == "tool"]
    assert {a["gen_ai.tool.name"] for a in tools} == {"echo", "tool_explode"}
    for a in tools:
        assert a["gen_ai.operation.name"] == "execute_tool"
        assert {"gen_ai.tool.call.arguments", "gen_ai.tool.call.result"} <= a.keys()
    # The MCP server is only in Dify's own attribute: the gateway does not read it.
    assert any(a.get("dify.tool.provider_type") == "mcp" for a in tools)


def test_wrapper_spans_are_not_model_calls(otlp_requests: list[dict[str, Any]]) -> None:
    chains = [
        _attrs(s) for s in _spans(otlp_requests) if _attrs(s).get("dify.span.kind") == "chain"
    ]
    assert chains
    assert all("gen_ai.operation.name" not in a for a in chains)
    # Identifiers and the end user ride on every span; the gateway drops them.
    assert all("gen_ai.user.id" in a and "dify.app_id" in a for a in chains)
