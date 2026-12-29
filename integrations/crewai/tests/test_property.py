# SPDX-License-Identifier: Apache-2.0
"""Property: no content string given to the connector appears in any event it declares."""

from __future__ import annotations

import json
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from crewai_undenia import Context, llm_events, tool_events

# Arbitrary text behind a marker that appears in no label, id or hash, so any
# occurrence in the output is a leak (Hypothesis also tries the module's own
# string constants, such as member names, which would otherwise match).
content = st.text(min_size=1, max_size=200).map(lambda s: f"SECRET~{s}")
CTX = Context("crew/Role", "Role", "agent-1", "task-1", "named-task")


def _dump(events: list[Any]) -> str:
    return json.dumps([e.data for e in events], ensure_ascii=False)


@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow])  # type: ignore[untyped-decorator]
@given(prompt=content, answer=content, system=content, error=content, failed=st.booleans())  # type: ignore[untyped-decorator]
def test_llm_events_leak_nothing(
    prompt: str, answer: str, system: str, error: str, failed: bool
) -> None:
    start = {
        "call_id": "c-1",
        "model": "gpt-x",
        "timestamp": "2026-12-22T10:00:00Z",
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "tools": [{"type": "function", "function": {"name": "t", "description": system}}],
    }
    end = {
        "call_id": "c-1",
        "response": answer,
        "error": f"Boom: {error}",
        "usage": {"prompt_tokens": 3, "completion_tokens": 4},
    }
    out = _dump(llm_events(start, end, ctx=CTX, provider="openai", failed=failed))
    for secret in (prompt, answer, system, error):
        assert secret not in out


@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow])  # type: ignore[untyped-decorator]
@given(args=content, result=content, error=content, as_string=st.booleans(), failed=st.booleans())  # type: ignore[untyped-decorator]
def test_tool_events_leak_nothing(
    args: str, result: str, error: str, as_string: bool, failed: bool
) -> None:
    tool_args: Any = json.dumps({"query": args}) if as_string else {"query": args}
    start = {"event_id": "e-1", "tool_name": "search", "tool_args": tool_args}
    end = {
        "started_event_id": "e-1",
        "tool_name": "search",
        "tool_args": {"query": args},
        "output": result,
        "error": RuntimeError(error),
    }
    events = tool_events(start, end, ctx=CTX, failed=failed)
    out = _dump(events)
    for secret in (args, result, error):
        assert secret not in out
    assert events[0].data["args_sha256"] == events[1].data["args_sha256"]


class _Recorder:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send_now(self, kind: str, data: Any) -> bool:
        self.sent.append(dict(data))
        return True


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])  # type: ignore[untyped-decorator]
@given(prompt=content, args=content)  # type: ignore[untyped-decorator]
def test_strict_hooks_leak_nothing(prompt: str, args: str) -> None:
    """What the strict-mode hooks declare before a call holds no content either."""
    from types import SimpleNamespace

    from crewai.events import crewai_event_bus

    from crewai_undenia import UndeniaListener

    recorder = _Recorder()
    with crewai_event_bus.scoped_handlers():
        listener = UndeniaListener(strict=True, client_factory=lambda a, n: recorder)  # type: ignore[arg-type,return-value]
        try:
            agent = SimpleNamespace(id="a", role="Role", tools=[])
            llm_ctx = SimpleNamespace(
                llm=SimpleNamespace(model="m"),
                messages=[{"role": "user", "content": prompt}],
                agent=agent,
                task=None,
                crew=None,
            )
            tool_ctx = SimpleNamespace(
                tool_name="search", tool_input={"q": args}, agent=agent, task=None, crew=None
            )
            assert listener._strict_llm_hook(llm_ctx) is None
            assert listener._strict_tool_hook(tool_ctx) is None
        finally:
            listener.disable()
    out = json.dumps(recorder.sent, ensure_ascii=False)
    assert len(recorder.sent) == 2
    for secret in (prompt, args):
        assert secret not in out
