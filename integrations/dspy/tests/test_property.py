# SPDX-License-Identifier: Apache-2.0
"""No content ever appears in an event, whatever DSPy hands over."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from dspy_undenia import CallRecord, llm_events, tool_events

MARK = "SECRETMARK"
secret = st.text(max_size=20).map(lambda s: MARK + s)
content = st.recursive(
    secret | st.integers() | st.floats() | st.none() | st.binary(max_size=8),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(secret, inner, max_size=3),
    max_leaves=8,
)


@settings(max_examples=150, deadline=None)
@given(content, content, secret, st.booleans())
def test_no_content_leaves(inputs: Any, output: Any, text: str, failed: bool) -> None:
    error = ValueError(text) if failed else None
    lm = SimpleNamespace(
        model="openai/m",
        model_type="chat",
        kwargs={"api_base": f"https://{MARK}:{MARK}@llm.example.com/{MARK}?k={MARK}"},
        history=[{"outputs": output, "messages": inputs, "usage": {"prompt_tokens": 1}}],
    )
    tool = SimpleNamespace(name="lookup", desc=text, func=print)
    given_lm = {"prompt": text, "messages": inputs, "kwargs": {"api_key": text, "stop": inputs}}
    events = [
        *llm_events(CallRecord("1", instance=lm, inputs=given_lm, outputs=output, error=error)),
        *tool_events(
            CallRecord("2", instance=tool, inputs={"kwargs": inputs}, outputs=output, error=error)
        ),
        *tool_events(
            CallRecord(
                "3",
                instance=object(),
                inputs={"tool_name": "lookup", "args": [text], "kwargs": {"q": inputs}},
                outputs=output,
                error=error,
            )
        ),
    ]
    assert len(events) == 6
    for event in events:
        assert MARK.lower() not in json.dumps(event.data).lower()
