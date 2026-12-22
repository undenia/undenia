# SPDX-License-Identifier: Apache-2.0
"""Record the arguments real LangChain passes to callback handlers, as JSON fixtures.

Run from integrations/langchain: ``uv run python -m tests.capture``. The
fake models answer with marker strings (no real content); run ids and
message ids are replaced by stable placeholders so the files do not change
between runs. The unit tests in ``test_mapping.py`` replay these files.
"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.fake import FakeListLLM
from langchain_core.language_models.fake_chat_models import (
    FakeListChatModel,
    GenericFakeChatModel,
)
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool

OUT = Path(__file__).parent / "fixtures"


def dump(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, BaseException):
        return {"__exception__": type(value).__name__}
    if hasattr(value, "generations"):  # LLMResult: dump each message in full
        return {
            "generations": [
                [
                    {
                        "text": g.text,
                        **(
                            {"message": g.message.model_dump(mode="json")}
                            if hasattr(g, "message")
                            else {}
                        ),
                    }
                    for g in group
                ]
                for group in value.generations
            ],
            "llm_output": value.llm_output,
        }
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {str(k): dump(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [dump(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


class Recorder(BaseCallbackHandler):
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def _add(self, hook: str, **kwargs: Any) -> None:
        self.calls.append({"hook": hook, **{k: dump(v) for k, v in kwargs.items()}})

    def on_chat_model_start(self, serialized: Any, messages: Any, **kw: Any) -> None:
        self._add("on_chat_model_start", serialized=serialized, messages=messages, **kw)

    def on_llm_start(self, serialized: Any, prompts: Any, **kw: Any) -> None:
        self._add("on_llm_start", serialized=serialized, prompts=prompts, **kw)

    def on_llm_end(self, response: Any, **kw: Any) -> None:
        self._add("on_llm_end", response=response, **kw)

    def on_llm_error(self, error: Any, **kw: Any) -> None:
        self._add("on_llm_error", error=error, **kw)

    def on_tool_start(self, serialized: Any, input_str: Any, **kw: Any) -> None:
        self._add("on_tool_start", serialized=serialized, input_str=input_str, **kw)

    def on_tool_end(self, output: Any, **kw: Any) -> None:
        self._add("on_tool_end", output=output, **kw)

    def on_tool_error(self, error: Any, **kw: Any) -> None:
        self._add("on_tool_error", error=error, **kw)


def stable(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    text = json.dumps(calls)
    ids: dict[str, str] = {}

    def repl(m: re.Match[str]) -> str:
        return ids.setdefault(m.group(0), f"00000000-0000-7000-8000-{len(ids) + 1:012d}")

    text = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", repl, text)
    text = re.sub(r'"repr": "[^"]*"', '"repr": "<repr>"', text)
    text = re.sub(r'"langchain-core": "[^"]*"', '"langchain-core": "<version>"', text)
    out: list[dict[str, Any]] = json.loads(text)
    return out


class Failing(GenericFakeChatModel):
    def _generate(self, *args: Any, **kwargs: Any) -> Any:
        raise ConnectionError("<message that must not leak>")


def answers() -> Iterator[AIMessage]:
    yield AIMessage(
        content="<answer>",
        usage_metadata={"input_tokens": 12, "output_tokens": 4, "total_tokens": 16},
    )


def main() -> None:
    OUT.mkdir(exist_ok=True)
    prompt = [SystemMessage("<system prompt>"), HumanMessage("<user prompt>")]

    def record(name: str, fn: Any) -> None:
        rec = Recorder()
        # Failures are part of what is recorded.
        with contextlib.suppress(Exception):
            fn({"callbacks": [rec], "metadata": {"undenia_agent_id": "fixture-agent"}})
        (OUT / f"{name}.json").write_text(json.dumps(stable(rec.calls), indent=2) + "\n")

    record(
        "chat_invoke", lambda c: GenericFakeChatModel(messages=answers()).invoke(prompt, config=c)
    )
    record(
        "chat_stream",
        lambda c: list(
            GenericFakeChatModel(messages=iter([AIMessage("<streamed answer>")])).stream(
                prompt, config=c
            )
        ),
    )
    record("chat_error", lambda c: Failing(messages=iter([])).invoke(prompt, config=c))
    record(
        "chat_list", lambda c: FakeListChatModel(responses=["<answer>"]).invoke(prompt, config=c)
    )
    record("llm_invoke", lambda c: FakeListLLM(responses=["<answer>"]).invoke("<prompt>", config=c))

    @tool
    def lookup(account: str, limit: int = 3) -> str:
        """Look up an account."""
        return "<tool result>"

    @tool
    def broken(query: str) -> str:
        """Always fails."""
        raise RuntimeError("<message that must not leak>")

    record("tool_invoke", lambda c: lookup.invoke({"account": "<arg>", "limit": 2}, config=c))
    record(
        "tool_call",
        lambda c: lookup.invoke(
            {
                "name": "lookup",
                "args": {"account": "<arg>"},
                "id": "call_fixture1",
                "type": "tool_call",
            },
            config=c,
        ),
    )
    record("tool_error", lambda c: broken.invoke({"query": "<arg>"}, config=c))


def parity() -> None:
    """Write parity.json: the hashes the Python mapping gives for each fixture.

    The TypeScript package checks that it computes the same hashes from the
    same payloads (``js/test/mapping.test.ts``).
    """
    from langchain_core.messages import ToolMessage

    from langchain_undenia._mapping import hash_value, request_body, response_body, tool_args

    vectors: dict[str, dict[str, str]] = {}
    for path in sorted(OUT.glob("*.json")):
        if path.name == "parity.json":
            continue
        out: dict[str, str] = {}
        for call in json.loads(path.read_text()):
            hook = call["hook"]
            if hook == "on_chat_model_start":
                out["request"] = hash_value(request_body(messages=call["messages"]))
            elif hook == "on_llm_start":
                out["request"] = hash_value(request_body(prompts=call["prompts"]))
            elif hook == "on_llm_end":
                out["response"] = hash_value(response_body(call["response"]))
            elif hook == "on_tool_start":
                out["args"] = hash_value(tool_args(call["input_str"], call.get("inputs")))
            elif hook == "on_tool_end":
                output = call["output"]
                if isinstance(output, dict) and output.get("type") == "tool":
                    output = ToolMessage.model_validate(output)
                out["result"] = hash_value(output)
        vectors[path.stem] = out
    (OUT / "parity.json").write_text(json.dumps(vectors, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
    parity()
