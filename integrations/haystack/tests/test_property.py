# SPDX-License-Identifier: Apache-2.0
"""No content ever appears in an event, whatever Haystack hands over."""

from __future__ import annotations

import json
from typing import Any

from haystack.dataclasses import ChatMessage, ToolCall
from hypothesis import given, settings
from hypothesis import strategies as st

from undenia_haystack import SpanRecord, approval_event, llm_events, tool_events

MARK = "SECRETMARK"
secret = st.text(max_size=20).map(lambda s: MARK + s)
content = st.recursive(
    secret | st.integers() | st.floats() | st.none() | st.binary(max_size=8),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(secret, inner, max_size=3),
    max_leaves=8,
)
STRATEGY = "haystack.agent.hook.human_in_the_loop.strategy"
INVOKER = {
    "haystack.component.input_spec": {"messages": None},
    "haystack.component.output_spec": {"tool_messages": None},
}


@settings(max_examples=150, deadline=None)
@given(content, content, secret, st.booleans())
def test_no_content_leaves(inputs: Any, output: Any, text: str, failed: bool) -> None:
    error = ValueError(text) if failed else None
    call = ToolCall("tool", {"q": text}, id="1")
    ask = ChatMessage.from_assistant(tool_calls=[call])
    answer = ChatMessage.from_tool(text, origin=call, error=failed)
    message = ChatMessage.from_user(text, meta={"usage": {"prompt_tokens": 1}, "note": text})

    def record(operation: str, given: Any, got: Any, **tags: Any) -> SpanRecord:
        return SpanRecord(
            operation, tags, input=given, output=got, has_input=True, has_output=True, error=error
        )

    events = [
        *llm_events(record("haystack.agent.step.llm", {"messages": inputs}, output)),
        *llm_events(record("haystack.agent.step.llm", inputs, {"replies": [message]})),
        *tool_events(record("haystack.agent.step.tool", inputs, output)),
        *tool_events(record("haystack.agent.step.tool", inputs, {"error": text})),
        *tool_events(
            record(
                "haystack.component.run",
                {"messages": [ask]},
                {"tool_messages": [answer]},
                **INVOKER,
            )
        ),
    ]
    decision = {f"{STRATEGY}.decision": "modify"}
    approval = approval_event(
        record(STRATEGY, {"tool_params": inputs}, {"final_tool_params": output}, **decision)
    )
    assert approval is not None
    for event in [*events, approval]:
        assert MARK not in json.dumps(event.data)
