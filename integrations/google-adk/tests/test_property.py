# SPDX-License-Identifier: Apache-2.0
"""Property: no prompt, answer, argument, result, error text or user id ever leaves the process."""

from __future__ import annotations

import asyncio

from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.tools.function_tool import FunctionTool
from google.genai import types
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from undenia.client import Client

from google_adk_undenia import UndeniaPlugin

from .conftest import MemoryTransport
from .recorded import RecordedContext


def lookup(query: str) -> dict[str, str]:
    """Look something up."""
    return {"query": query}


TOOL = FunctionTool(lookup)


def drive(
    prompt: str,
    instruction: str,
    answer: str,
    argument: str,
    result: str,
    message: str,
    user: str,
    session: str,
) -> tuple[str, int]:
    """Run every callback once with these contents; the raw events sent and their number."""
    transport = MemoryTransport()
    plugin = UndeniaPlugin(
        client_factory=lambda a, n: Client(
            agent_id=a, agent_name=n, transport=transport, flush_interval=0.01
        ),
        environ={},
    )
    ctx = RecordedContext(
        agent_name="agent",
        invocation_id="e-1",
        function_call_id="adk-call-1",
        _invocation_context={"app_name": "app", "user_id": user, "session": {"id": session}},
    )
    request = LlmRequest(
        model="gemini-2.5-flash",
        contents=[types.Content(role="user", parts=[types.Part(text=prompt)])],
        config=types.GenerateContentConfig(system_instruction=instruction),
    )
    response = LlmResponse(
        content=types.Content(
            role="model",
            parts=[
                types.Part(text=answer),
                types.Part(function_call=types.FunctionCall(name="lookup", args={"q": argument})),
            ],
        ),
        error_message=message,
        error_code=message,
    )
    error = RuntimeError(f"{message} {prompt}")
    error.status = message  # type: ignore[attr-defined]

    async def run() -> None:
        await plugin.before_model_callback(callback_context=ctx, llm_request=request)
        await plugin.after_model_callback(callback_context=ctx, llm_response=response)
        await plugin.before_model_callback(callback_context=ctx, llm_request=request)
        await plugin.on_model_error_callback(callback_context=ctx, llm_request=request, error=error)
        args = {"query": argument}
        await plugin.before_tool_callback(tool=TOOL, tool_args=args, tool_context=ctx)
        await plugin.after_tool_callback(
            tool=TOOL, tool_args=args, tool_context=ctx, result={"output": result}
        )
        await plugin.on_tool_error_callback(
            tool=TOOL, tool_args=args, tool_context=ctx, error=error
        )

    asyncio.run(run())
    assert plugin.flush(2)
    plugin.shutdown(1)
    return transport.raw.decode("utf-8"), len(transport.events)


# Member names, labels and versions: text that is in every event whatever the content.
SKELETON = drive(*(["<placeholder>"] * 8))[0]

# Long enough that a coincidental match with an id or a hash is impossible.
secrets = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters='"\\'),
    min_size=12,
    max_size=60,
).filter(lambda s: s.strip() == s and len(set(s)) > 4 and s not in SKELETON)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])  # type: ignore[untyped-decorator]
@given(  # type: ignore[untyped-decorator]
    prompt=secrets,
    instruction=secrets,
    answer=secrets,
    argument=secrets,
    result=secrets,
    message=secrets,
    user=secrets,
    session=secrets,
)
def test_no_content_leaks(
    prompt: str,
    instruction: str,
    answer: str,
    argument: str,
    result: str,
    message: str,
    user: str,
    session: str,
) -> None:
    raw, count = drive(prompt, instruction, answer, argument, result, message, user, session)
    assert count >= 6
    for secret in (prompt, instruction, answer, argument, result, message, user, session):
        assert secret not in raw
        assert secret.encode("unicode_escape").decode() not in raw
