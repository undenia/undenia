# SPDX-License-Identifier: Apache-2.0
"""A Strands Agents app exercising every case the receiver must map.

One agent (``invoice_agent``) with two tools, run four times:

1. a model call that asks for a tool, the tool call, and the final answer
   (non-streamed request where the release supports ``stream=False``);
2. the same through ``Agent.stream_async`` (streamed request);
3. a failed model call (the provider answers 400);
4. a failed tool call (the tool raises; Strands hands the error back to the
   model, which answers).

``APP_SETUP`` picks how the spans leave the process:

* ``documented`` — the setup of the guide: ``StrandsTelemetry().setup_otlp_exporter()``
  (batch processor, OTLP/HTTP exporter configured by the standard
  ``OTEL_EXPORTER_OTLP_TRACES_*`` variables);
* ``simple`` — Strands' telemetry on a tracer provider with one export per
  span (fixture capture: every span reaches the receiver alone, as calls of
  a long run do).

``APP_AGENT_ID`` (default ``invoice-agent-1``; empty to leave it out) is
declared with ``Agent(trace_attributes={"gen_ai.agent.id": ..., "gen_ai.agent.name": ...})``, which
Strands copies to every span of the agent from 1.19.0. ``OPENAI_BASE_URL`` /
``OPENAI_API_KEY`` point the model at a provider (the fake one, directly or
through the gateway's LLM proxy). ``APP_TOOL_DELAY`` (seconds) slows the
tools down. Prints the elapsed time as JSON; exits 0 unless the agent itself
broke.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from typing import Any

from opentelemetry import trace as trace_api
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from strands import Agent, tool
from strands.models.openai import OpenAIModel
from strands.telemetry import StrandsTelemetry
from strands.telemetry.config import get_otel_resource

PROMPT_TEXT = "CANARY-PROMPT-8801 what does alice owe on invoice 77?"
STREAM_PROMPT = "CANARY-STREAM-8802 stream the answer for invoice 77"
CHARGE_PROMPT = "CHARGE CANARY-CHARGE-8803 charge alice's card"
FAIL_PROMPT = "CANARY-FAIL-8804 this call fails"
SYSTEM_TEXT = "CANARY-SYSTEM-8805 answer tersely"
TOOL_RESULT = "CANARY-RESULT-8806 invoice 77: 42"
TOOL_ERROR = "CANARY-TOOLERROR-8807 card processor password rejected"
AGENT_NAME = "invoice_agent"
MARKS = (
    PROMPT_TEXT,
    STREAM_PROMPT,
    CHARGE_PROMPT,
    FAIL_PROMPT,
    SYSTEM_TEXT,
    TOOL_RESULT,
    TOOL_ERROR,
)


def setup() -> StrandsTelemetry:
    if os.environ.get("APP_SETUP", "documented") == "simple":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider = TracerProvider(resource=get_otel_resource())
        provider.add_span_processor(SimpleSpanProcessor(OTLPSpanExporter()))
        # Strands' tracer uses the global provider.
        trace_api.set_tracer_provider(provider)
        return StrandsTelemetry(tracer_provider=provider)
    return StrandsTelemetry().setup_otlp_exporter()


def _delay() -> None:
    time.sleep(float(os.environ.get("APP_TOOL_DELAY", "0")))


@tool
def lookup_invoice(customer: str, note: str) -> str:
    """Look up what a customer owes.

    Args:
        customer: the customer.
        note: a note for the lookup.
    """
    _delay()
    return TOOL_RESULT


@tool
def charge_card(customer: str, note: str) -> str:
    """Charge a customer's card.

    Args:
        customer: the customer.
        note: a note for the charge.
    """
    _delay()
    raise RuntimeError(TOOL_ERROR)


def model(model_id: str = "gpt-e2e", stream: bool = True) -> OpenAIModel:
    config: dict[str, Any] = {}
    if not stream and "stream" in getattr(OpenAIModel.OpenAIConfig, "__annotations__", {}):
        config["stream"] = False
    return OpenAIModel(
        client_args={
            "api_key": os.environ.get("OPENAI_API_KEY", "unused"),
            "base_url": os.environ["OPENAI_BASE_URL"],
            "max_retries": 0,
        },
        model_id=model_id,
        **config,
    )


def agent(m: OpenAIModel, tools: list[Any]) -> Agent:
    agent_id = os.environ.get("APP_AGENT_ID", "invoice-agent-1")
    attrs = {"gen_ai.agent.id": agent_id, "gen_ai.agent.name": AGENT_NAME} if agent_id else {}
    return Agent(
        model=m,
        name=AGENT_NAME,
        system_prompt=SYSTEM_TEXT,
        tools=tools,
        callback_handler=None,
        trace_attributes=attrs,
    )


async def run_cases() -> None:
    # 1. Tool call and answer.
    agent(model(stream=False), [lookup_invoice])(PROMPT_TEXT)
    # 2. Streamed.
    async for _ in agent(model(), [lookup_invoice]).stream_async(STREAM_PROMPT):
        pass
    # 3. Failed model call.
    try:
        result = agent(model("always-fails"), [])(FAIL_PROMPT)
    except Exception as exc:
        print(f"model call failed as expected: {type(exc).__name__}", file=sys.stderr)
    else:
        raise SystemExit(f"the failing model answered: {result!r}"[:300])
    # 4. Failed tool call: Strands gives the error to the model, which answers.
    agent(model(), [charge_card])(CHARGE_PROMPT)


def main() -> int:
    telemetry = setup()
    started = time.monotonic()
    asyncio.run(run_cases())
    elapsed = time.monotonic() - started
    telemetry.tracer_provider.shutdown()
    print(json.dumps({"elapsed": elapsed}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
