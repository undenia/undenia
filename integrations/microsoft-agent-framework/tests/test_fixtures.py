# SPDX-License-Identifier: Apache-2.0
"""Mapping checks on the spans captured from real Microsoft Agent Framework releases.

Each attribute the receiver's GenAI table reads (``gateway/src/otlp/tables.rs``)
is checked on the spans Agent Framework emits, for the lowest supported
release and the locked one, with the default (latest) conventions and with
the v1.36 baseline. Known gaps are asserted too, so that an Agent Framework
change shows up here first (design 0021).
"""

from __future__ import annotations

import json
import re

import app
import fake_provider
import pytest

from spans import ALL, BASELINE, FIXTURES, VERSIONS, SpanData, load, vtuple

CANARY = re.compile(r"CANARY-[A-Z]+-[0-9]+")
# Five cases: tool (2 calls), stream (2), model-error (1), tool-error (2),
# chat-completions (2).
MODEL_CALLS = 9
TOOL_CALLS = 4
CONTENT = (
    "gen_ai.input.messages",
    "gen_ai.output.messages",
    "gen_ai.system_instructions",
    "gen_ai.tool.call.arguments",
    "gen_ai.tool.call.result",
)


def mark(text: str) -> str:
    """A canary of the app as it reads in a fixture (scrubbed to ``MARK``)."""
    return CANARY.sub("MARK", text)


def model_calls(spans: list[SpanData]) -> list[SpanData]:
    return [s for s in spans if s.attrs.get("gen_ai.operation.name") == "chat"]


def tool_calls(spans: list[SpanData]) -> list[SpanData]:
    return [s for s in spans if s.attrs.get("gen_ai.operation.name") == "execute_tool"]


def agents(spans: list[SpanData]) -> list[SpanData]:
    return [s for s in spans if s.attrs.get("gen_ai.operation.name") == "invoke_agent"]


def test_lowest_and_locked_releases_are_covered() -> None:
    assert VERSIONS[0] == "1.0.0"
    assert len(VERSIONS) >= 2
    assert BASELINE, "a capture with the v1.36 baseline conventions"
    for v in ALL:
        versions = json.loads((FIXTURES / v / "versions.json").read_text())
        assert versions["agent-framework-core"] == v.split("-")[0]


@pytest.mark.parametrize("version", ALL)
def test_one_request_per_case(version: str) -> None:
    names = sorted(p.name for p in (FIXTURES / version).glob("*.pb"))
    assert names == [
        "00-tool.pb",
        "01-stream.pb",
        "02-model-error.pb",
        "03-tool-error.pb",
        "04-chat-completions.pb",
    ]


@pytest.mark.parametrize("version", ALL)
def test_every_span_comes_from_agent_framework(version: str) -> None:
    spans = load(version)
    assert {s.scope for s in spans} == {"agent_framework"}
    # Agent Framework 1.0.0 reports its scope version as 0.0.0.
    expected = "0.0.0" if vtuple(version) < (1, 1) else version.split("-", maxsplit=1)[0]
    assert {s.scope_version for s in spans} == {expected}
    assert len(model_calls(spans)) == MODEL_CALLS
    assert len(tool_calls(spans)) == TOOL_CALLS
    assert len(agents(spans)) == 5


@pytest.mark.parametrize("version", VERSIONS)
def test_model_calls(version: str) -> None:
    calls = model_calls(load(version))
    for s in calls:
        assert s.name == f"chat {s.attrs['gen_ai.request.model']}"
        assert s.attrs["gen_ai.provider.name"] == "openai"
        assert s.attrs["gen_ai.request.model"] in ("gpt-e2e", fake_provider.FAILING_MODEL)
        # Request content travels even when the call fails.
        assert "gen_ai.input.messages" in s.attrs
    ok = [s for s in calls if not s.error]
    assert len(ok) == MODEL_CALLS - 1
    for s in ok:
        assert "gen_ai.output.messages" in s.attrs
        assert s.attrs["gen_ai.usage.input_tokens"] > 0
        assert s.attrs["gen_ai.usage.output_tokens"] > 0
        assert s.attrs["gen_ai.response.model"] == "gpt-e2e"
        assert s.attrs["gen_ai.response.id"].startswith(("resp_maf_", "chatcmpl-maf-"))
        if vtuple(version) >= (1, 29):
            assert s.attrs["gen_ai.response.finish_reasons"]
    # The second call of a Responses API run continues the first one.
    assert any(s.attrs.get("gen_ai.conversation.id", "").startswith("resp_maf_") for s in ok)
    prompt = mark(app.PROMPT)
    instructions = mark(app.INSTRUCTIONS)
    first = next(s for s in ok if prompt in s.attrs["gen_ai.input.messages"])
    if vtuple(version) >= (1, 29):
        assert instructions in first.attrs["gen_ai.system_instructions"]
    else:
        # Agent Framework 1.0 puts the instructions in the input messages.
        assert instructions in first.attrs["gen_ai.input.messages"]
    assert mark(fake_provider.ANSWER) in json.dumps([s.attrs["gen_ai.output.messages"] for s in ok])
    failed = [s for s in calls if s.error]
    assert [s.attrs["gen_ai.request.model"] for s in failed] == [fake_provider.FAILING_MODEL]
    assert failed[0].attrs["error.type"] == "ChatClientException"
    assert "gen_ai.output.messages" not in failed[0].attrs
    assert [n for n, _ in failed[0].events] == ["exception"]


@pytest.mark.parametrize("version", VERSIONS)
def test_tool_calls(version: str) -> None:
    spans = load(version)
    tools = tool_calls(spans)
    asked = {
        part["id"]
        for s in model_calls(spans)
        for msg in json.loads(s.attrs.get("gen_ai.output.messages", "[]"))
        for part in msg["parts"]
        if part["type"] == "tool_call"
    }
    assert sorted(s.attrs["gen_ai.tool.name"] for s in tools) == [
        "charge_card",
        "lookup_invoice",
        "lookup_invoice",
        "lookup_invoice",
    ]
    for s in tools:
        assert s.name == f"execute_tool {s.attrs['gen_ai.tool.name']}"
        # The model's own tool call id: a tool call joins the response that asked for it.
        assert s.attrs["gen_ai.tool.call.id"] in asked
        args = json.loads(s.attrs["gen_ai.tool.call.arguments"])
        assert args == {"query": mark(fake_provider.TOOL_ARGS["query"])}
    ok = [s for s in tools if not s.error]
    assert len(ok) == 3
    for s in ok:
        assert s.attrs["gen_ai.tool.call.result"].startswith(mark(app.TOOL_RESULT))
    failed = next(s for s in tools if s.error)
    assert failed.attrs["gen_ai.tool.name"] == "charge_card"
    assert "gen_ai.tool.call.result" not in failed.attrs
    assert failed.attrs["error.type"] == "RuntimeError"
    types = [a.get("exception.type") for n, a in failed.events if n == "exception"]
    assert types == ["RuntimeError"]


@pytest.mark.parametrize("version", ALL)
def test_agent_identity_is_on_the_agent_span_only(version: str) -> None:
    spans = load(version)
    for s in agents(spans):
        assert s.name == f"invoke_agent {app.AGENT_NAME}"
        assert s.attrs["gen_ai.agent.id"] == app.AGENT_ID
        assert s.attrs["gen_ai.agent.name"] == app.AGENT_NAME
        # Not a model call: the receiver records nothing for it.
        provider = s.attrs.get("gen_ai.provider.name", s.attrs.get("gen_ai.system"))
        assert provider == "microsoft.agent_framework"
    # Gap: model and tool spans carry no agent identity. The receiver finds it
    # on the ancestor when both are in the same OTLP request; the helper's
    # AgentIdentityProcessor copies it onto every span (design 0021).
    for s in [*model_calls(spans), *tool_calls(spans)]:
        assert "gen_ai.agent.id" not in s.attrs
        assert "gen_ai.agent.name" not in s.attrs


@pytest.mark.parametrize("version", ALL)
def test_calls_are_children_of_their_agent_span(version: str) -> None:
    spans = load(version)
    for s in [*model_calls(spans), *tool_calls(spans)]:
        parent = next((a for a in agents(spans) if a.span_id == s.parent_span_id), None)
        if s.file == "01-stream.pb" and vtuple(version) < (1, 2, 2):
            # Gap: Agent Framework 1.0.0 to 1.2.1 starts the spans of a
            # streamed run without a parent; fixed in 1.2.2.
            assert s.parent_span_id == b""
            continue
        assert parent is not None, (version, s.file, s.name)
        assert parent.file == s.file


@pytest.mark.parametrize("version", BASELINE)
def test_baseline_conventions_carry_no_content(version: str) -> None:
    """With the v1.36 baseline the spans keep identifiers but lose all content."""
    spans = load(version)
    for s in [*model_calls(spans), *tool_calls(spans)]:
        assert not set(CONTENT) & s.attrs.keys(), (s.name, s.attrs.keys())
    for s in model_calls(spans):
        assert s.attrs["gen_ai.system"] == "openai"
        assert "gen_ai.provider.name" not in s.attrs
    for s in tool_calls(spans):
        assert s.attrs["gen_ai.tool.call.id"].startswith("call_maf_")


@pytest.mark.parametrize("version", ALL)
def test_fixtures_hold_no_content_key_or_local_path(version: str) -> None:
    for path in (FIXTURES / version).glob("*.pb"):
        raw = path.read_bytes()
        for needle in (
            b"CANARY-",
            b"fixture-key",
            b"Bearer",
            b"/home/",
            b"/root/",
            b"/tmp/",
            b"site-packages",
            b"Traceback",
        ):
            assert needle not in raw, (path.name, needle)
