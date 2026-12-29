# SPDX-License-Identifier: Apache-2.0
"""The mapping on spans recorded from the lowest and the newest Haystack tested."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from haystack.dataclasses import ChatMessage

from undenia_haystack import UndeniaTracer

from . import scenarios
from .conftest import MemoryTransport
from .fake_openai import ANSWER_TEXT, ERROR_TEXT, TOOL_ARG_VALUE

RECORDINGS = sorted((Path(__file__).parent / "fixtures").glob("haystack-*.json"))
SECRETS = (
    scenarios.PROMPT_TEXT,
    scenarios.SYSTEM_TEXT,
    scenarios.RESULT_TEXT,
    scenarios.TOOL_ERROR_TEXT,
    ANSWER_TEXT,
    TOOL_ARG_VALUE,
    ERROR_TEXT,
    "robert",
)


def revive(value: Any) -> Any:
    if isinstance(value, dict):
        if "$chat_message" in value:
            return ChatMessage.from_dict(value["$chat_message"])
        return {k: revive(v) for k, v in value.items()}
    if isinstance(value, list):
        return [revive(v) for v in value]
    return value


def replay(tracer: UndeniaTracer, records: list[dict[str, Any]]) -> None:
    """Open the recorded spans again, in the same tree."""

    def run(record: dict[str, Any], parent: Any) -> None:
        with tracer.trace(record["operation"], revive(record["tags"]), parent) as span:
            contents = record["content"]
            for key in [k for k in contents if k.endswith("input")]:
                span.set_content_tag(key, revive(contents[key]))
            for child in records:
                if child["parent"] == record["id"]:
                    run(child, span)
            for key in [k for k in contents if k.endswith("output")]:
                span.set_content_tag(key, revive(contents[key]))
            if record["error"]:
                raise type(record["error"], (Exception,), {})(ERROR_TEXT)

    for root in [r for r in records if r["parent"] is None]:
        try:
            run(root, None)
        except Exception as exc:
            assert str(exc) == ERROR_TEXT  # noqa: PT017


@pytest.mark.parametrize("path", RECORDINGS, ids=lambda p: p.stem)
def test_recorded_spans(path: Path, make_tracer: Any, transport: MemoryTransport) -> None:
    recorded = json.loads(path.read_text())["scenarios"]
    kinds = {}
    events: dict[str, list[dict[str, Any]]] = {}
    tracer = make_tracer()
    for name, records in recorded.items():
        transport.lines.clear()
        replay(tracer, records)
        assert tracer.flush()
        events[name] = transport.events
        kinds[name] = [e["kind"] for e in events[name]]
        for secret in SECRETS:
            assert secret.encode() not in transport.raw
    llm = ["llm.request", "llm.response"]
    assert kinds == {
        "model_call": llm,
        "streamed_model_call": llm,
        "failed_model_call": llm,
        "tool_calls": [*llm, "mcp.call", "mcp.result", "mcp.call", "mcp.result", *llm],
    }
    assert tracer.stats.errors == 0
    answer = events["model_call"][1]["data"]
    assert (answer["model"], answer["tokens_in"], answer["tokens_out"]) == (
        "fake-model-2026",
        11,
        7,
    )
    failed = events["failed_model_call"][1]["data"]
    assert (failed["status"], failed["error"]) == ("error", "BadRequestError")
    results = [e["data"] for e in events["tool_calls"] if e["kind"] == "mcp.result"]
    assert sorted((r["tool"], r["status"]) for r in results) == [
        ("broken", "error"),
        ("lookup", "ok"),
    ]
    # The same content gives the same hash in both releases.
    request = events["model_call"][0]["data"]["body_sha256"]
    assert request == events["failed_model_call"][0]["data"]["body_sha256"]
    assert request == "wPxg5qSxdSIoUT" + request[14:]
