# SPDX-License-Identifier: Apache-2.0
"""What Goose sends to an OpenAI-compatible provider, from a recorded session.

These facts are what the setup relies on; a Goose release that changes them
breaks this test before it breaks users.
"""

from __future__ import annotations

from typing import Any

import run


def _with_tools(requests: list[dict[str, Any]], model: str) -> list[dict[str, Any]]:
    return [r for r in requests if r["body"].get("model") == model and r["body"].get("tools")]


def test_goose_calls_chat_completions_with_streamed_usage(
    goose_requests: list[dict[str, Any]],
) -> None:
    """The gateway gets token counts from streams only with ``include_usage``."""
    assert {r["path"] for r in goose_requests} == {"/v1/chat/completions"}
    for r in goose_requests:
        assert r["body"]["stream"] is True
        assert r["body"]["stream_options"] == {"include_usage": True}


def test_extension_tools_are_prefixed_by_the_extension_key(
    goose_requests: list[dict[str, Any]],
) -> None:
    names = {
        t["function"]["name"]
        for r in _with_tools(goose_requests, "gpt-test")
        for t in r["body"]["tools"]
    }
    assert {"records__lookup", "records__drop_table", "docs__search"} <= names
    # With --strict, only the routed extensions and load_skill remain.
    assert names - {n for n in names if n.startswith(("records__", "docs__"))} == {"load_skill"}


def test_recipe_offers_only_its_extensions(goose_requests: list[dict[str, Any]]) -> None:
    names = {
        t["function"]["name"]
        for r in _with_tools(goose_requests, "gpt-recipe")
        for t in r["body"]["tools"]
    }
    assert "filesystem__list_directory" in names
    assert all(n.startswith("filesystem__") or n == "load_skill" for n in names)


def test_fake_provider_plan_follows_goose_messages(
    goose_requests: list[dict[str, Any]],
) -> None:
    steps = [run.next_step(r["body"]) for r in _with_tools(goose_requests, "gpt-test")]
    names = [call["function"]["name"] if call else None for _, call in steps]
    assert names == ["records__lookup", "docs__search", "records__drop_table", None]
    tool_messages = [
        m
        for r in _with_tools(goose_requests, "gpt-test")
        for m in r["body"]["messages"]
        if m["role"] == "tool"
    ]
    assert all(m["tool_call_id"].startswith("call_") for m in tool_messages)


def test_session_title_request_has_no_tools(goose_requests: list[dict[str, Any]]) -> None:
    first = goose_requests[0]["body"]
    assert "tools" not in first
    assert run.next_step(first) == ("text", None)
