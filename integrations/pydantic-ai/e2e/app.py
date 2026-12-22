# SPDX-License-Identifier: Apache-2.0
"""A Pydantic AI app exercising every case the receiver must map.

One agent (``invoice_agent``) with two tools, run five times:

1. a model call that asks for a tool, the tool call, and the final answer;
2. a streamed model call;
3. a failed model call (the provider answers 429);
4. a failed tool call (the tool raises);
5. a ``FallbackModel`` whose first model fails and second answers.

``APP_SETUP`` picks how the spans leave the process:

* ``plain`` — no Undenia code: the OpenTelemetry SDK, the OTLP/HTTP exporter
  configured by the standard ``OTEL_EXPORTER_OTLP_TRACES_*`` variables, and
  ``Agent.instrument_all()``;
* ``helper`` — ``undenia_pydantic_ai.instrument()`` (``UNDENIA_ENDPOINT``,
  ``UNDENIA_TOKEN``);
* ``simple`` — like ``plain`` with one export per span (fixture capture).

``OPENAI_BASE_URL`` / ``OPENAI_API_KEY`` point the model at a provider (the
fake one, directly or through the gateway's LLM proxy). ``APP_SERVICE`` is the
``service.name``. ``APP_TOOL_DELAY`` (seconds) slows the tools down so that a
short batch delay exports the calls before the run span. Prints the elapsed
time as JSON; exits 0 unless the agent itself broke.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time

from openai import AsyncOpenAI
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
from pydantic_ai import Agent
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

PROMPT_TEXT = "PROMPT-MARK-7701 what does alice owe on invoice 77?"
STREAM_PROMPT = "PROMPT-MARK-7702 stream the answer"
CHARGE_PROMPT = "CHARGE PROMPT-MARK-7703 charge alice's card"
FALLBACK_PROMPT = "PROMPT-MARK-7704 answer with the backup model"
SYSTEM_TEXT = "SYSTEM-MARK-7705 answer tersely"
TOOL_RESULT = "RESULT-MARK-7706 invoice 77: 42"
TOOL_ERROR = "TOOL-ERROR-MARK-7707 card processor password rejected"
AGENT_NAME = "invoice_agent"


def setup() -> TracerProvider | None:
    mode = os.environ.get("APP_SETUP", "plain")
    service = os.environ.get("APP_SERVICE", "pydantic-ai-app")
    if mode == "helper":
        import undenia_pydantic_ai

        undenia_pydantic_ai.instrument(service_name=service, service_version="1.0.0", timeout=3.0)
        return None
    resource = Resource.create({"service.name": service, "service.version": "1.0.0"})
    provider = TracerProvider(resource=resource)
    exporter = OTLPSpanExporter(timeout=3)
    if mode == "simple":
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    else:
        provider.add_span_processor(BatchSpanProcessor(exporter))
    from opentelemetry import trace

    trace.set_tracer_provider(provider)
    Agent.instrument_all()
    return provider


def model(name: str) -> OpenAIChatModel:
    client = AsyncOpenAI(
        base_url=os.environ["OPENAI_BASE_URL"], api_key=os.environ["OPENAI_API_KEY"], max_retries=0
    )
    return OpenAIChatModel(name, provider=OpenAIProvider(openai_client=client))


def main() -> int:
    provider = setup()
    delay = float(os.environ.get("APP_TOOL_DELAY", "0"))
    agent = Agent(model("gpt-e2e"), name=AGENT_NAME, instructions=SYSTEM_TEXT, retries=0)

    @agent.tool_plain
    def lookup_invoice(customer: str, note: str) -> str:
        """Look an invoice up."""
        time.sleep(delay)
        return TOOL_RESULT

    @agent.tool_plain
    def charge_card(customer: str, note: str) -> str:
        """Charge a card."""
        time.sleep(delay)
        raise RuntimeError(TOOL_ERROR)

    async def runs() -> None:
        # One event loop for every run: the OpenAI client is bound to it.
        answer = (await agent.run(PROMPT_TEXT)).output
        if "ANSWER-MARK" not in answer:
            raise SystemExit("no answer")
        plain = Agent(model("gpt-e2e"), name=AGENT_NAME)
        async with plain.run_stream(STREAM_PROMPT) as result:
            streamed = "".join([chunk async for chunk in result.stream_text(delta=True)])
        if "ANSWER-MARK" not in streamed:
            raise SystemExit("no streamed answer")
        try:
            await Agent(model("always-fails"), name=AGENT_NAME).run(PROMPT_TEXT)
        except Exception as err:
            if "429" not in str(err):
                raise
        else:
            raise SystemExit("the failing model answered")
        try:
            await agent.run(CHARGE_PROMPT)
        except RuntimeError as err:
            if str(err) != TOOL_ERROR:
                raise
        else:
            raise SystemExit("the failing tool succeeded")
        fallback = Agent(FallbackModel(model("always-fails"), model("gpt-backup")), name=AGENT_NAME)
        if "ANSWER-MARK" not in (await fallback.run(FALLBACK_PROMPT)).output:
            raise SystemExit("no fallback answer")

    started = time.monotonic()
    asyncio.run(runs())
    if provider is not None:
        provider.shutdown()
    print(json.dumps({"seconds": round(time.monotonic() - started, 3)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
