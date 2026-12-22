# SPDX-License-Identifier: Apache-2.0
"""Record real OpenAI Agents SDK spans as test fixtures.

Runs the real SDK against ``tests/fake_openai.py`` (no network, no key) and
writes every finished span, with its data, to ``tests/fixtures/spans.json``.
The content is already synthetic (marker strings), so nothing needs to be
replaced. Re-run after an SDK upgrade::

    uv run python tests/fixtures/capture.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from importlib.metadata import version
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

from agents import (  # noqa: E402
    Agent,
    GuardrailFunctionOutput,
    OpenAIChatCompletionsModel,
    OpenAIResponsesModel,
    RunConfig,
    Runner,
    function_tool,
    input_guardrail,
    set_trace_processors,
)
from agents.mcp import MCPServerStdio  # noqa: E402
from agents.tracing import Span, Trace, TracingProcessor  # noqa: E402
from openai import AsyncOpenAI  # noqa: E402
from tests.fake_openai import FAIL_MODEL, serve  # noqa: E402

PROMPT = "PROMPT-MARK-1187 what is the weather for carol"


def jsonable(value: Any) -> Any:
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return {"__pydantic__": type(value).__name__, "value": dump(mode="json")}
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


class Recorder(TracingProcessor):
    def __init__(self) -> None:
        self.spans: list[dict[str, Any]] = []
        self.workflow: str | None = None

    def on_trace_start(self, trace: Trace) -> None:
        self.workflow = trace.name

    def on_trace_end(self, trace: Trace) -> None:
        return

    def on_span_start(self, span: Span[Any]) -> None:
        return

    def on_span_end(self, span: Span[Any]) -> None:
        data = span.span_data
        attrs = {k: jsonable(getattr(data, k, None)) for k in getattr(data, "__slots__", ())}
        self.spans.append(
            {
                "class": type(data).__name__,
                "type": data.type,
                "attrs": attrs,
                "trace_id": span.trace_id,
                "span_id": span.span_id,
                "parent_id": span.parent_id,
                "started_at": span.started_at,
                "ended_at": span.ended_at,
                "error": jsonable(span.error),
            }
        )

    def shutdown(self) -> None:
        return

    def force_flush(self) -> None:
        return


@function_tool
def lookup(query: str) -> str:
    """Look the weather up."""
    return "RESULT-MARK-3302 sunny for " + query


@function_tool
def broken(query: str) -> str:
    """A tool that fails."""
    raise ValueError("BOOM-MARK-7710 " + query)


@input_guardrail
async def polite(ctx: Any, agent: Any, data: Any) -> GuardrailFunctionOutput:
    return GuardrailFunctionOutput(output_info=None, tripwire_triggered=False)


async def scenario(
    url: str, *, api: str, stream: bool, tool: str, sensitive: bool, model: str = "gpt-test"
) -> dict[str, Any]:
    client = AsyncOpenAI(base_url=url, api_key="test-key-not-secret")
    llm: Any = (
        OpenAIResponsesModel(model, client)
        if api == "responses"
        else OpenAIChatCompletionsModel(model, client)
    )
    recorder = Recorder()
    set_trace_processors([recorder])
    tools: list[Any] = {"lookup": [lookup], "broken": [broken], "none": []}[tool]
    specialist = Agent(name="Weather specialist", model=llm, tools=tools)
    triage = Agent(name="Triage", model=llm, handoffs=[specialist], input_guardrails=[polite])
    config = RunConfig(trace_include_sensitive_data=sensitive, workflow_name="weather-desk")
    try:
        if stream:
            result = Runner.run_streamed(triage, PROMPT, run_config=config)
            async for _ in result.stream_events():
                pass
        else:
            await Runner.run(triage, PROMPT, run_config=config)
        outcome = "ok"
    except Exception as exc:
        outcome = type(exc).__name__
    return {"outcome": outcome, "workflow": recorder.workflow, "spans": recorder.spans}


async def mcp_scenario(url: str) -> dict[str, Any]:
    recorder = Recorder()
    set_trace_processors([recorder])
    params = {"command": sys.executable, "args": [str(HERE.parent / "mcp_server.py")]}
    async with MCPServerStdio(params=params, name="notes") as server:  # type: ignore[arg-type]
        llm = OpenAIResponsesModel("gpt-test", AsyncOpenAI(base_url=url, api_key="test-key"))
        agent = Agent(name="Notes", model=llm, mcp_servers=[server])
        await Runner.run(agent, PROMPT)
    return {"outcome": "ok", "workflow": recorder.workflow, "spans": recorder.spans}


async def main() -> None:
    out: dict[str, Any] = {"openai_agents_version": version("openai-agents"), "scenarios": {}}
    with serve() as url:
        s = out["scenarios"]
        s["responses_tool"] = await scenario(
            url, api="responses", stream=False, tool="lookup", sensitive=True
        )
        s["responses_stream"] = await scenario(
            url, api="responses", stream=True, tool="lookup", sensitive=True
        )
        s["responses_failed"] = await scenario(
            url, api="responses", stream=False, tool="none", sensitive=True, model=FAIL_MODEL
        )
        s["chat_broken_tool"] = await scenario(
            url, api="chat", stream=False, tool="broken", sensitive=True
        )
        s["chat_stream"] = await scenario(
            url, api="chat", stream=True, tool="lookup", sensitive=True
        )
        s["responses_withheld"] = await scenario(
            url, api="responses", stream=False, tool="lookup", sensitive=False
        )
        s["chat_withheld"] = await scenario(
            url, api="chat", stream=False, tool="broken", sensitive=False
        )
        s["mcp"] = await mcp_scenario(url)
    (HERE / "spans.json").write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
