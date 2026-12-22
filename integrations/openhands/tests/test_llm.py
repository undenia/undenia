# SPDX-License-Identifier: Apache-2.0
"""The LiteLLM logger subclass: which conversation made a model call."""

from __future__ import annotations

import time
from typing import Any

import pytest

pytest.importorskip("openhands.sdk")

import litellm

from openhands_undenia import Recorder
from openhands_undenia._llm import OpenHandsLLMLogger, session_from_kwargs

from .conftest import MemoryTransport


def test_session_from_kwargs() -> None:
    assert session_from_kwargs({}) is None
    assert session_from_kwargs({"extra_headers": {"X-LiteLLM-Session-Id": " c1 "}}) == "c1"
    assert (
        session_from_kwargs({"optional_params": {"extra_headers": {"x-litellm-session-id": "c2"}}})
        == "c2"
    )
    nested = {
        "additional_args": {
            "complete_input_dict": {"extra_headers": {"x-litellm-session-id": "c3"}}
        }
    }
    assert session_from_kwargs(nested) == "c3"
    assert session_from_kwargs({"extra_headers": {"x-litellm-session-id": ""}}) is None


def test_with_agent_names_the_conversation() -> None:
    rec = Recorder(transport=MemoryTransport())
    logger = OpenHandsLLMLogger(rec, transport=MemoryTransport())
    out = logger._with_agent(
        {"litellm_params": {"metadata": {"a": 1}}, "extra_headers": {"x-litellm-session-id": "c9"}}
    )
    assert out["litellm_params"]["metadata"] == {"a": 1, "undenia_agent_id": "c9"}
    assert logger._with_agent("not a mapping") == "not a mapping"
    rec.close(0.5)
    logger.close(0.5)


def test_with_agent_never_raises() -> None:
    rec = Recorder(transport=MemoryTransport())
    logger = OpenHandsLLMLogger(rec, transport=MemoryTransport())

    class Bad(dict[str, Any]):
        def get(self, *_: Any, **__: Any) -> Any:
            raise RuntimeError("odd kwargs")

    kwargs = Bad()
    assert logger._with_agent(kwargs) is kwargs
    assert rec.stats.errors == 1


def test_model_call_inside_an_openhands_call_context() -> None:
    from openhands.sdk.llm.call_context import LLMCallContext, llm_call_context_scope

    sink = MemoryTransport()
    rec = Recorder(transport=sink, flush_interval=0.01)
    rec.identity("conv-ctx", "CodeActAgent")
    logger = OpenHandsLLMLogger(rec, transport=sink, flush_interval=0.01)
    litellm.callbacks.append(logger)
    try:
        with llm_call_context_scope(LLMCallContext(session_id="conv-ctx")):
            litellm.completion(
                model="openai/gpt-test",
                messages=[{"role": "user", "content": "PROMPT-CTX-1"}],
                mock_response="ANSWER-CTX-1",
                api_key="unused",
            )
        deadline = time.monotonic() + 10
        while len(sink.events) < 2:
            assert time.monotonic() < deadline
            logger.flush(1.0)
            time.sleep(0.05)
    finally:
        litellm.callbacks.remove(logger)
        for name in (
            "success_callback",
            "_async_success_callback",
            "failure_callback",
            "_async_failure_callback",
        ):
            items = getattr(litellm, name)
            while logger in items:
                items.remove(logger)
    assert {e["agent"]["id"] for e in sink.events} == {"conv-ctx"}
    assert {e["agent"]["name"] for e in sink.events} == {"OpenHands CodeActAgent"}
    assert b"PROMPT-CTX-1" not in sink.raw and b"ANSWER-CTX-1" not in sink.raw
    logger.close(1.0)
