# SPDX-License-Identifier: Apache-2.0
"""The mapping on hook payloads captured from real Goose releases (content replaced)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from undenia.client import content_sha256

from undenia_goose_hooks import LOCAL_SERVER, build_events
from undenia_goose_hooks._mapping import call_id, hash_value, is_skipped, tool_extension

from .conftest import FIXTURE_FILES, load_fixture, version_of

POST_EVENTS = {"PostToolUse", "PostToolUseFailure"}


def test_fixtures_cover_the_payload_generations() -> None:
    versions = {version_of(p) for p in FIXTURE_FILES}
    assert (1, 34, 0) in versions  # first release with hooks
    assert (1, 48, 0) in versions  # adds tool_call_id
    assert (1, 64, 0) in versions  # adds tool_output and error


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: p.stem)
def test_post_mode_on_captured_payloads(path: Path) -> None:
    fixture = load_fixture(path)
    version = version_of(path)
    payloads: list[dict[str, Any]] = fixture["scenarios"]["post"]
    events = [
        e
        for p in payloads
        for e in build_events(
            p, goose_version=fixture["goose_version"], skip_extensions=["records"], unique="u1"
        )
    ]
    # shell ok, shell failing, write; the routed `records` extension is skipped.
    assert [e.kind for e in events] == ["mcp.call", "mcp.result"] * 3
    calls, results = events[0::2], events[1::2]
    assert [e.data["tool"] for e in calls] == ["shell", "shell", "write"]
    assert all(e.data["server"] == LOCAL_SERVER for e in events)
    assert all(
        e.data["via"] == {"name": "goose", "version": fixture["goose_version"]} for e in events
    )
    assert all("source" not in e.data for e in events)
    assert [r.data["status"] for r in results] == ["ok", "error", "ok"]
    assert [c.data["call_id"] for c in calls] == [r.data["call_id"] for r in results]
    posts = [
        p for p in payloads if p["event"] in POST_EVENTS and p["tool_name"] != "records__lookup"
    ]
    for payload, call, result in zip(posts, calls, results, strict=True):
        assert call.data["args_sha256"] == content_sha256(payload["tool_input"])
        assert call.data["session_id"] == payload["session_id"]
        assert call.data["working_dir_sha256"] == content_sha256(payload["working_dir"])
        assert call.data["goose_event"] == payload["event"]
        if version >= (1, 64, 0):
            assert result.data["result_sha256"] == content_sha256(payload["tool_output"])
            assert "result_missing" not in result.data
        else:
            assert result.data["result_sha256"] == content_sha256(b"")
            assert result.data["result_missing"] is True
    if version >= (1, 48, 0):
        assert [c.data["call_id"] for c in calls] == ["call_0", "call_1", "call_2"]
        assert not any("call_id_derived" in c.data for c in calls)
    else:
        assert all(c.data["call_id_derived"] is True for c in calls)
        assert all(c.data["call_id"].endswith(":u1") for c in calls)
    failed = results[1].data
    if version >= (1, 64, 0):
        assert failed["error"] == "tool_error"
        assert failed["exit_code"] == 3
        assert failed["error_sha256"] == content_sha256(posts[1]["error"])
    else:
        assert failed["error"] == "failed"
        assert "exit_code" not in failed


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: p.stem)
def test_pre_and_post_mode_on_captured_payloads(path: Path) -> None:
    fixture = load_fixture(path)
    events = [
        e
        for p in fixture["scenarios"]["pre"]
        for e in build_events(p, mode="pre-and-post", unique="ignored")
    ]
    assert [e.kind for e in events] == ["mcp.call", "mcp.result"]
    assert events[0].data["declared_before_call"] is True
    assert "declared_before_call" not in events[1].data
    # Without tool_call_id, both hooks derive the same id (no per-run part).
    assert events[0].data["call_id"] == events[1].data["call_id"]
    assert "ignored" not in events[0].data["call_id"]
    assert events[0].data["args_sha256"] == events[1].data["args_sha256"]


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: p.stem)
def test_post_mode_ignores_pre_tool_use(path: Path) -> None:
    pres = [p for p in load_fixture(path)["scenarios"]["post"] if p["event"] == "PreToolUse"]
    assert pres
    assert all(build_events(p) == [] for p in pres)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"event": "SessionStart", "session_id": "s"},
        {"event": "UserPromptSubmit", "message": "hello"},
        {"event": "AfterShellExecution", "tool_name": "shell"},
        {"event": "PostToolUse"},
        {"event": "PostToolUse", "tool_name": "  "},
        {"event": "PostToolUse", "tool_name": 3},
        {"event": ["PostToolUse"], "tool_name": "shell"},
    ],
)
def test_payloads_that_give_nothing(payload: dict[str, Any]) -> None:
    assert build_events(payload) == []
    assert build_events(payload, mode="pre-and-post") == []


def test_extension_prefix_and_skip() -> None:
    assert tool_extension("todo__todo_write") == "todo"
    assert tool_extension("shell") is None
    assert tool_extension("__x") is None
    assert tool_extension("x__") is None
    assert is_skipped("records__lookup", {"records"})
    assert not is_skipped("records_lookup", {"records"})
    assert not is_skipped("shell", {"shell"})
    events = build_events({"event": "PostToolUse", "tool_name": "apps__list_apps"})
    assert events[0].data["extension"] == "apps"
    assert (
        build_events({"event": "PostToolUse", "tool_name": "apps__x"}, skip_extensions=["apps"])
        == []
    )


def test_call_id_derivation() -> None:
    sha = content_sha256({})
    assert call_id({"tool_call_id": " c-1 "}, sha, "u") == ("c-1", False)
    the_id, derived = call_id({"session_id": "s", "tool_name": "shell"}, sha, None)
    assert derived and the_id == f"s:shell:{sha[:16]}"
    assert call_id({}, sha, "u")[0] == f"goose:unknown:{sha[:16]}:u"
    long_id = call_id({"tool_call_id": "x" * 1000}, sha, None)[0]
    assert len(long_id.encode()) == 256


def test_failure_without_output_and_without_input() -> None:
    events = build_events(
        {"event": "PostToolUseFailure", "tool_name": "shell", "error": "denied by policy"}
    )
    call, result = events
    assert call.data["args_sha256"] == content_sha256({})
    assert result.data["error"] == "call_failed"
    assert result.data["result_missing"] is True
    assert result.data["error_sha256"] == content_sha256("denied by policy")
    assert "denied" not in str(result.data)


def test_output_details() -> None:
    def result(output: object) -> dict[str, Any]:
        return build_events({"event": "PostToolUse", "tool_name": "shell", "tool_output": output})[
            1
        ].data

    assert result({"structuredContent": {"exit_code": 0}})["exit_code"] == 0
    assert "exit_code" not in result({"structuredContent": {"exit_code": True}})
    assert "exit_code" not in result({"structuredContent": {"exit_code": 2**40}})
    assert "exit_code" not in result({"structuredContent": "x"})
    assert "exit_code" not in result("plain text")
    assert result("plain text")["result_sha256"] == content_sha256("plain text")
    floats = result({"content": [{"annotations": {"priority": 0.5}}]})
    assert floats["result_sha256"] == content_sha256(
        {"content": [{"annotations": {"priority": 0.5}}]}
    )


def test_deeply_nested_values_use_the_fallback_hash() -> None:
    deep: Any = "leaf"
    for _ in range(40):
        deep = {"n": deep}
    sha, fallback = hash_value(deep)
    assert fallback and len(sha) == 43
    events = build_events(
        {"event": "PostToolUse", "tool_name": "write", "tool_input": deep, "tool_output": deep}
    )
    assert events[0].data["args_hash"] == "json-sorted"
    assert events[1].data["result_hash"] == "json-sorted"
    assert events[0].data["args_sha256"] == sha
    assert hash_value(None) == (content_sha256(b""), False)


def test_labels_are_cut_and_version_optional() -> None:
    events = build_events(
        {"event": "PostToolUse", "tool_name": "t" * 1000, "session_id": "s" * 1000},
        goose_version="1." * 100,
    )
    data = events[0].data
    assert len(data["tool"]) == 256
    assert len(data["session_id"]) == 256
    assert len(data["via"]["version"]) == 64
    assert build_events({"event": "PostToolUse", "tool_name": "x"})[0].data["via"] == {
        "name": "goose"
    }
