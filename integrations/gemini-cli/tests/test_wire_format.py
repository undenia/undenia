# SPDX-License-Identifier: Apache-2.0
"""What Gemini CLI really sends, recorded from 0.74.1 (content replaced).

These tests pin the facts the setup and the documentation rely on, and settle
the story's questions about Gemini CLI's OpenTelemetry export.
"""

from __future__ import annotations

from typing import Any

Requests = list[dict[str, Any]]


def calls(reqs: Requests, model: str = "gemini-test") -> Requests:
    return [r for r in reqs if f"/models/{model}:" in r["path"]]


def declared(req: dict[str, Any]) -> list[str]:
    return [
        str(d["name"]) for t in req["body"]["tools"] for d in t.get("functionDeclarations") or []
    ]


def test_model_calls_use_the_streamed_gemini_api(gemini_requests: Requests) -> None:
    # The session ran three times (gateway telemetry, then two local collectors).
    session = calls(gemini_requests)[:7]
    assert len(calls(gemini_requests)) == 21
    # The model is in the path; the body has no "model" or "stream" field,
    # so the gateway's generic upstream records neither (see the design).
    assert all(
        r["path"] == "/v1beta/models/gemini-test:streamGenerateContent?alt=sse" for r in session
    )
    assert all("model" not in r["body"]["keys"] for r in gemini_requests)
    assert all("stream" not in r["body"]["keys"] for r in gemini_requests)
    # Gemini CLI keeps no state at the provider: each request carries the history.
    assert [len(r["body"]["contents"]) for r in session] == [1, 3, 5, 7, 9, 11, 13]


def test_mcp_tools_are_offered_with_their_server_prefix(gemini_requests: Requests) -> None:
    names = declared(calls(gemini_requests)[0])
    assert {"mcp_records_lookup", "mcp_records_drop_table", "mcp_docs_search"} <= set(names)


def test_builtin_tools_run_inside_gemini_cli(gemini_requests: Requests) -> None:
    names = set(declared(calls(gemini_requests)[0]))
    # Shell commands and file edits never cross the gateway as tool calls;
    # their arguments and results only travel inside the next model request,
    # which the gateway records by hash.
    assert {"run_shell_command", "write_file", "replace", "read_file"} <= names
    # Web search is a model call with Google Search grounding: through the gateway.
    assert "google_web_search" in names
    # web_fetch fetches URLs from the Gemini CLI machine, not through the gateway.
    assert "web_fetch" in names


def test_tool_results_go_back_in_the_next_request(gemini_requests: Requests) -> None:
    last = calls(gemini_requests)[-1]["body"]["contents"]
    parts = [p for c in last for p in c["parts"]]
    called = [p["functionCall"]["name"] for p in parts if "functionCall" in p]
    answered = [p["functionResponse"]["name"] for p in parts if "functionResponse" in p]
    assert (
        called
        == answered
        == [
            "run_shell_command",
            "run_shell_command",
            "write_file",
            "mcp_records_lookup",
            "mcp_docs_search",
            "mcp_records_drop_table",
        ]
    )


def test_system_settings_hide_the_unwrapped_server(gemini_requests: Requests) -> None:
    names = set(declared(calls(gemini_requests, "gemini-managed")[0]))
    assert "mcp_records_lookup" in names
    assert not any("bare" in n for n in names)


# --- OpenTelemetry (Settle: arguments, or only names and durations?) --------


def test_default_telemetry_holds_names_ids_durations_and_counts(otel: dict[str, Any]) -> None:
    off = otel["log_prompts_off"]
    tool = set(off["spans"]["tool_call"])
    assert {"gen_ai.tool.name", "gen_ai.tool.call_id", "gen_ai.operation.name"} <= tool
    assert not tool & {"gen_ai.input.messages", "gen_ai.output.messages"}
    log = set(off["logs"]["gemini_cli.tool_call"])
    assert {"function_name", "duration_ms", "success", "decision"} <= log
    assert "function_args" not in log
    assert "prompt" not in off["logs"]["gemini_cli.user_prompt"]
    assert "response_text" not in off["logs"]["gemini_cli.api_response"]


def test_log_prompts_adds_content(otel: dict[str, Any]) -> None:
    on = otel["log_prompts_on"]
    assert {"gen_ai.input.messages", "gen_ai.output.messages"} <= set(on["spans"]["tool_call"])
    assert "function_args" in on["logs"]["gemini_cli.tool_call"]
    assert "prompt" in on["logs"]["gemini_cli.user_prompt"]
    assert "response_text" in on["logs"]["gemini_cli.api_response"]


def test_resource_holds_the_command_line_and_user(otel: dict[str, Any]) -> None:
    resource = set(otel["log_prompts_off"]["resource"])
    assert {"process.command_args", "process.owner", "host.name"} <= resource
    assert {"service.name", "service.version", "session.id"} <= resource


def test_receiver_maps_gemini_cli_spans(otel: dict[str, Any]) -> None:
    # Gemini CLI's spans carry gen_ai.operation.name = llm_call / tool_call /
    # agent_call... and gen_ai.tool.call_id: the receiver's Gemini CLI table
    # maps llm_call and built-in tool_call spans (#151; checked end to end
    # through otlp.grpc_listen and /v1/otlp over HTTP).
    spans = otel["log_prompts_off"]["spans"]
    assert {"llm_call", "tool_call"} <= set(spans)
    assert "gen_ai.tool.call_id" in spans["tool_call"]
    assert "gen_ai.agent.name" in spans["tool_call"]
    receiver = otel["receiver"]
    assert receiver["spans"] > 0
    assert receiver["log_records"] > 0
    assert receiver["metrics_requests"] > 0
    assert 0 < receiver["spans_recorded"] < receiver["spans"]
    assert receiver["declared_events"] == 2 * receiver["spans_recorded"]
