# SPDX-License-Identifier: Apache-2.0
"""Property: no prompt, answer, tool argument or result appears in any emitted event."""

from __future__ import annotations

import asyncio
import string

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from llama_index.core.agent.workflow import FunctionAgent
from llama_index.core.base.llms.types import ChatMessage
from llama_index.core.tools import FunctionTool
from undenia.client import Client

from undenia_llamaindex import UndeniaRecorder, undenia_agent

from .conftest import MemoryTransport
from .fakes import ScriptedLLM, call

# Long enough that a match inside a base64url hash is practically impossible.
secret = st.text(
    alphabet=string.ascii_letters + string.digits + " éàü@.-", min_size=12, max_size=200
).filter(lambda s: len(s.strip()) >= 12)


@settings(  # type: ignore[untyped-decorator]
    max_examples=30, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)
@given(  # type: ignore[untyped-decorator]
    system=secret,
    prompt=secret,
    answer=secret,
    arg=secret,
    result=secret,
    thread=secret,
    stream=st.booleans(),
)
def test_no_content_leaks(
    system: str, prompt: str, answer: str, arg: str, result: str, thread: str, stream: bool
) -> None:
    transport = MemoryTransport()

    def make(agent_id: str, agent_name: str) -> Client:
        return Client(agent_id=agent_id, transport=transport, flush_interval=0.01)

    def echo(value: str) -> str:
        """Echo."""
        return result

    recorder = UndeniaRecorder(client_factory=make).attach()
    try:
        llm = ScriptedLLM(script=[answer, answer, call("echo", value=arg), answer])
        messages = [
            ChatMessage(role="system", content=system),
            ChatMessage(role="user", content=prompt),
        ]
        if stream:
            list(llm.stream_chat(messages))
        else:
            llm.chat(messages)
        llm.complete(prompt)
        agent = FunctionAgent(
            name="prop_agent",
            tools=[FunctionTool.from_defaults(echo)],
            llm=llm,
            system_prompt=system,
            streaming=stream,
        )

        async def go() -> None:
            # A free-form instrument tag (a user id, a thread id) is never copied.
            from llama_index.core.instrumentation.dispatcher import (  # type: ignore[attr-defined]
                instrument_tags,
            )

            with instrument_tags({"thread_id": thread}), undenia_agent("prop-agent"):
                await agent.run(user_msg=prompt)

        asyncio.run(go())
    finally:
        recorder.detach()
        recorder.close(timeout=2.0)
    wire = transport.wire
    assert len(transport.lines) == 10
    for value in (system, prompt, answer, arg, result, thread):
        for piece in {value, value.strip()}:
            assert piece.encode() not in wire
