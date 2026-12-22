# SPDX-License-Identifier: Apache-2.0
"""The export checks of the end-to-end script, on a recorded export."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import Any

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from checks import (
    Expectations,
    ExportCheckError,
    check_export,
    count_leaks,
    is_digest,
    parse_events,
)

Export = Callable[[list[dict[str, Any]]], bytes]
EXPECT = Expectations(agent="goose-e2e")
SECRETS = {"prompt": "PROMPT-MARK-3318", "token": "ugw1.claims.mac"}


def test_recorded_export_passes(events: list[dict[str, Any]], export_of: Export) -> None:
    raw = export_of(events)
    assert count_leaks(raw, SECRETS.values()) == 0
    done = check_export(raw, EXPECT)
    assert "tool denied by the gateway policy recorded as blocked" in done
    assert "recipe extension call recorded (server filesystem)" in done
    assert len(done) == 14


def test_recipe_is_optional(events: list[dict[str, Any]], export_of: Export) -> None:
    without = [e for e in events if e["data"].get("server") != "filesystem"]
    with pytest.raises(ExportCheckError, match="recipe"):
        check_export(export_of(without), EXPECT)
    check_export(export_of(without), Expectations(agent="goose-e2e", recipe=False))


def test_parse_events_skips_checkpoints_and_blank_lines(
    events: list[dict[str, Any]], export_of: Export
) -> None:
    raw = export_of(events) + b"\n\n"
    assert len(parse_events(raw)) == len(events)


def test_is_digest() -> None:
    assert is_digest("A" * 43)
    assert not is_digest("A" * 64)
    assert not is_digest("+" * 43)
    assert not is_digest(None)


def _mutate(events: list[dict[str, Any]], kind: str, server: str | None = None) -> dict[str, Any]:
    for e in events:
        if e["kind"] == kind and (server is None or e["data"].get("server") == server):
            return e
    raise AssertionError(kind)


Mutation = Callable[[list[dict[str, Any]]], None]


def _drop_kind(kind: str, server: str | None = None) -> Mutation:
    def apply(events: list[dict[str, Any]]) -> None:
        events.remove(_mutate(events, kind, server))

    return apply


def _set(kind: str, key: str, value: object, server: str | None = None) -> Mutation:
    def apply(events: list[dict[str, Any]]) -> None:
        _mutate(events, kind, server)["data"][key] = value

    return apply


def _declared(events: list[dict[str, Any]]) -> None:
    _mutate(events, "llm.request")["data"]["source"] = "declared"


def _other_agent(events: list[dict[str, Any]]) -> None:
    _mutate(events, "mcp.call")["agent"]["id"] = "someone-else"


def _no_stream(events: list[dict[str, Any]]) -> None:
    for e in events:
        if e["kind"] == "llm.request":
            e["data"]["stream"] = False


def _ok_failure(events: list[dict[str, Any]]) -> None:
    for e in events:
        if e["kind"] == "llm.response" and e["data"].get("model") == "always-fails":
            e["data"]["status"] = 200


def _allowed_drop(events: list[dict[str, Any]]) -> None:
    for e in events:
        if e["data"].get("tool") == "drop_table" and e["kind"] == "mcp.call":
            e["data"]["policy"] = "allow"


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (_declared, "none declared"),
        (_other_agent, "attributed to the gateway token"),
        (_drop_kind("llm.response"), "pairs"),
        (_set("llm.request", "body_sha256", "not-a-digest"), "by hash only"),
        (_set("llm.response", "request_id", "unmatched"), "has its llm.response"),
        (_no_stream, "streamed"),
        (_ok_failure, "rejected model call"),
        (_set("llm.response", "status", 500), "status 200"),
        (_drop_kind("mcp.result", "records"), "stdio extension call recorded"),
        (_set("mcp.result", "status", "tool_error", "records"), "status ok"),
        (_drop_kind("mcp.call", "docs"), "Streamable HTTP extension call recorded"),
        (_set("mcp.result", "status", "upstream_error", "docs"), "Streamable HTTP tool result"),
        (_allowed_drop, "denied by the gateway policy"),
    ],
)
def test_each_check_detects_its_failure(
    events: list[dict[str, Any]], export_of: Export, mutation: Mutation, message: str
) -> None:
    events = copy.deepcopy(events)
    mutation(events)
    with pytest.raises(ExportCheckError, match=message):
        check_export(export_of(events), EXPECT)


SAFE = st.characters(min_codepoint=0x21, max_codepoint=0x7E, exclude_characters='"\\')


@settings(max_examples=60, deadline=None)
@given(secret=st.text(alphabet=SAFE, min_size=12, max_size=40), where=st.integers(0, 41))
def test_any_leaked_content_is_detected(secret: str, where: int) -> None:
    """Property: content placed anywhere in any event makes the check fail."""
    from tests.conftest import load_events, to_export

    events = load_events()
    target = events[where % len(events)]
    assume(count_leaks(to_export(events), [secret]) == 0)
    target["data"]["leak"] = f"x{secret}x"
    assert count_leaks(to_export(events), [secret, "absent-value-0000"]) == 1


def test_fixture_holds_no_content(events: list[dict[str, Any]]) -> None:
    raw = json.dumps(events)
    for word in ("MARK", "bob", "salary", "payroll", "ugw1"):
        assert word not in raw
