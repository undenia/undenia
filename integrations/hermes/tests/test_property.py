# SPDX-License-Identifier: Apache-2.0
"""Property: no prompt, answer, argument, result or error text ever leaves the process."""

from __future__ import annotations

import json
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from hermes_undenia import UndeniaPlugin

from .conftest import MemoryTransport

# Arbitrary text behind a marker that appears in no label, id or hash, so any
# occurrence in the output is a leak (Hypothesis also tries the module's own
# string constants, such as member names, which would otherwise match).
secrets = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters='"\\'),
    min_size=1,
    max_size=60,
).map(lambda s: f"SECRET~{s}")


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])  # type: ignore[untyped-decorator]
@given(prompt=secrets, answer=secrets, argument=secrets, result=secrets, message=secrets)  # type: ignore[untyped-decorator]
def test_no_content_leaks(
    prompt: str, answer: str, argument: str, result: str, message: str
) -> None:
    transport = MemoryTransport()
    from undenia.client import Client

    plugin = UndeniaPlugin(
        client_factory=lambda a, n: Client(
            agent_id=a, agent_name=n, transport=transport, flush_interval=0.01
        ),
        profile=lambda: "coder",
        toolset_lookup=lambda name: None,
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": message},
        {"role": "user", "content": prompt},
    ]
    common = {
        "session_id": "s1",
        "turn_id": "t1",
        "api_request_id": "t1:api:1",
        "provider": "custom",
        "model": "m",
        "base_url": "https://api.example.com/v1",
    }
    plugin.on_pre_api_request(
        **common,
        user_message=prompt,
        system_prompt=message,
        conversation_history=messages,
        request_messages=messages,
        request={"method": "POST", "body": {"messages": messages}},
    )
    plugin.on_post_api_request(
        **common,
        response={"assistant_message": {"content": answer}},
        assistant_message={"content": answer},
        usage={"input_tokens": 1, "output_tokens": 2},
    )
    plugin.on_api_request_error(
        **common,
        error={"type": "BadRequestError", "message": f"{message} {prompt}"},
        status_code=400,
        request={"body": {"messages": messages}},
    )
    plugin.on_post_auxiliary_call(**common, error=f"APIError: {prompt}", error_type="APIError")
    tool = {"tool_name": "terminal", "tool_call_id": "c1", "args": {"command": argument}}
    plugin.on_pre_tool_call(**tool)
    plugin.on_post_tool_call(
        **tool,
        result=json.dumps({"output": result}),
        status="error",
        error_type="tool_error",
        error_message=f"{message} {result}",
    )
    assert plugin.flush(2.0)
    plugin.close()
    raw = b"\n".join(transport.lines).decode("utf-8")
    assert len(transport.lines) == 6
    for secret in (prompt, answer, argument, result, message):
        assert secret not in raw
        assert json.dumps(secret)[1:-1] not in raw
