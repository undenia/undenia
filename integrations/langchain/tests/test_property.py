# SPDX-License-Identifier: Apache-2.0
"""Property: no prompt, answer, tool argument or result appears in any emitted event."""

from __future__ import annotations

import string
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool
from undenia.client import Client

from langchain_undenia import UndeniaCallbackHandler

from .conftest import MemoryTransport

# Long enough that a match inside a base64url hash is practically impossible.
secret = st.text(
    alphabet=string.ascii_letters + string.digits + " éàü@.-", min_size=12, max_size=200
).filter(lambda s: len(s.strip()) >= 12)


@settings(  # type: ignore[untyped-decorator]
    max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)
@given(  # type: ignore[untyped-decorator]
    system=secret, prompt=secret, answer=secret, arg=secret, result=secret, stream=st.booleans()
)
def test_no_content_leaks(
    system: str, prompt: str, answer: str, arg: str, result: str, stream: bool
) -> None:
    transport = MemoryTransport()

    def make(agent_id: str, agent_name: str) -> Client:
        return Client(agent_id=agent_id, transport=transport, flush_interval=0.01)

    handler = UndeniaCallbackHandler(client_factory=make)
    config: Any = {"callbacks": [handler], "configurable": {"thread_id": prompt}}
    model = GenericFakeChatModel(messages=iter([AIMessage(answer)]))
    messages = [SystemMessage(system), HumanMessage(prompt)]
    if stream:
        list(model.stream(messages, config=config))
    else:
        model.invoke(messages, config=config)

    @tool
    def echo(value: str) -> str:
        """Echo."""
        return result

    echo.invoke({"value": arg}, config=config)
    handler.close(timeout=2.0)
    wire = transport.wire
    assert len(transport.lines) == 4
    for value in (system, prompt, answer, arg, result):
        for piece in {value, value.strip()}:
            assert piece.encode() not in wire
