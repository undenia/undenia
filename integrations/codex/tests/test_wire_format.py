# SPDX-License-Identifier: Apache-2.0
"""What Codex CLI really sends, recorded from 0.179.0 (content replaced).

These tests pin the facts the setup and the documentation rely on, and settle
the story's questions about Codex's OpenTelemetry export.
"""

from __future__ import annotations

from typing import Any

Requests = list[dict[str, Any]]


def responses(reqs: Requests) -> Requests:
    return [r for r in reqs if r["path"].endswith("/responses")]


def test_model_calls_use_the_streamed_responses_api(codex_requests: Requests) -> None:
    calls = responses(codex_requests)
    assert len(calls) >= 7
    assert all(r["path"] == "/v1/responses" for r in calls)
    assert all(r["body"]["stream"] is True for r in calls)
    # Codex keeps no state at the provider: each request carries the history.
    assert all(r["body"]["store"] is False for r in calls)


def test_mcp_tools_are_offered_as_namespaces(codex_requests: Requests) -> None:
    tools = responses(codex_requests)[1]["body"]["tools"]
    namespaces = {
        t["name"]: [x["name"] for x in t["tools"]] for t in tools if t["type"] == "namespace"
    }
    assert namespaces["mcp__records"] == ["drop_table", "lookup"]
    assert namespaces["mcp__docs"] == ["search"]


def test_builtin_tools_run_inside_codex(codex_requests: Requests) -> None:
    tools = responses(codex_requests)[1]["body"]["tools"]
    functions = {t.get("name") for t in tools if t["type"] == "function"}
    # Shell commands (and the file edits they make) never cross the gateway as
    # tool calls; their arguments and outputs only travel inside the next
    # model request, which the gateway records by hash.
    assert {"exec_command", "write_stdin"} <= functions
    # Web search is a provider-side tool: it happens inside the model call.
    assert any(t["type"] == "web_search" for t in tools)


def test_tool_results_go_back_in_the_next_request(codex_requests: Requests) -> None:
    calls = [r for r in responses(codex_requests) if r["body"]["model"] == "gpt-test"]
    last = calls[-1]["body"]["input"]
    kinds = [i.get("type") for i in last]
    assert kinds.count("function_call") == 5
    assert kinds.count("function_call_output") == 5
    namespaces = {i.get("namespace") for i in last if i.get("type") == "function_call"}
    assert namespaces == {None, "mcp__records", "mcp__docs"}


def test_analytics_go_to_the_provider_base_url(codex_requests: Requests) -> None:
    # With an OTLP log exporter configured, Codex asks the provider for turn
    # costs: through the gateway, recorded as an llm.* exchange on that endpoint.
    assert any(r["path"] == "/v1/analytics/codex/turn-costs" for r in codex_requests)


# --- OpenTelemetry (Settle: arguments, or only names and durations?) --------


def test_log_events_carry_arguments_and_outputs(otel: dict[str, Any]) -> None:
    tool_result = set(otel["logs"]["codex.tool_result"])
    assert {"arguments", "output", "tool_name", "call_id", "success", "duration_ms"} <= tool_result
    assert {"mcp_server", "output_truncated"} <= tool_result
    # The prompt attribute is present; Codex writes "[REDACTED]" unless
    # otel.log_user_prompt is true.
    assert "prompt" in otel["logs"]["codex.user_prompt"]


def test_traces_carry_names_ids_durations_and_lengths_only(otel: dict[str, Any]) -> None:
    event = set(otel["span_events"]["codex.tool_result"])
    assert {"tool_name", "call_id", "success", "duration_ms", "arguments_length"} <= event
    assert {"output_length", "tool_origin", "mcp_tool"} <= event
    assert not event & {"arguments", "output", "prompt"}
    assert "prompt" not in otel["span_events"]["codex.user_prompt"]
    for keys in otel["spans"].values():
        assert not set(keys) & {"arguments", "output", "prompt", "cmd", "command"}


def test_spans_follow_no_convention_the_receiver_maps(otel: dict[str, Any]) -> None:
    # The receiver (gateway/src/otlp) maps GenAI, OpenInference and Vercel AI
    # spans. Codex's spans carry none of their marker attributes, so the
    # receiver accepts them and records nothing (checked end to end).
    markers = {
        "gen_ai.operation.name",
        "gen_ai.provider.name",
        "gen_ai.system",
        "gen_ai.tool.name",
        "gen_ai.agent.name",
        "llm.request.type",
        "openinference.span.kind",
        "ai.operationId",
    }
    for keys in otel["spans"].values():
        assert not set(keys) & markers
    assert "exec_command" in otel["spans"]
    assert otel["traces_to_receiver"] and set(otel["traces_to_receiver"]) == {200}
