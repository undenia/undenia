# SPDX-License-Identifier: Apache-2.0
"""A Microsoft Agent Framework app exercising every case the receiver must map.

One agent (``invoice_agent``, id ``invoice-agent-1``) with two tools, run
through five cases:

1. ``tool``: a model call that asks for a tool, the tool call, and the final
   answer (``OpenAIChatClient``, the Responses API);
2. ``stream``: the same, streamed;
3. ``model-error``: a failed model call (the provider answers 429);
4. ``tool-error``: a failed tool call (the tool raises), then the answer;
5. ``chat-completions``: case 1 with ``OpenAIChatCompletionClient``.

``APP_SETUP`` picks how the spans leave the process:

* ``plain``: no Undenia code, Agent Framework's own
  ``configure_otel_providers()`` reading the standard ``OTEL_EXPORTER_OTLP_*``
  variables and ``ENABLE_SENSITIVE_DATA``;
* ``manual``: the OpenTelemetry SDK set up by hand (OTLP/HTTP exporter from
  ``OTEL_EXPORTER_OTLP_TRACES_*``) and ``enable_instrumentation()``;
* ``helper``: ``undenia_agent_framework.instrument()`` (``UNDENIA_ENDPOINT``,
  ``UNDENIA_TOKEN``);
* ``capture``: like ``manual``, one OTLP request per case (fixture capture).

``OPENAI_BASE_URL`` / ``OPENAI_API_KEY`` point the model at a provider (the
fake one, directly or through the gateway's LLM proxy). ``APP_SERVICE`` is the
``service.name``; ``APP_CASES`` a comma-separated subset of the cases.
``APP_TOOL_DELAY`` (seconds) slows the tools down, so that a short batch delay
exports the calls before the agent span. Prints the elapsed time and the
answers' count as JSON; exits 0 unless the agent itself broke.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections.abc import Callable
from typing import Any

from agent_framework import Agent, tool
from agent_framework.openai import OpenAIChatClient, OpenAIChatCompletionClient

PROMPT = "CANARY-PROMPT-8811 what does alice owe on invoice 77?"
STREAM_PROMPT = "CANARY-PROMPT-8812 stream it: what does alice owe?"
CHARGE_PROMPT = "CHARGE CANARY-PROMPT-8813 charge alice's card"
FAIL_PROMPT = "CANARY-PROMPT-8814 this call fails"
CC_PROMPT = "CANARY-PROMPT-8815 what does alice owe, via chat completions?"
INSTRUCTIONS = "CANARY-SYSTEM-8816 answer tersely"
TOOL_RESULT = "CANARY-RESULT-8817 invoice 77: 42"
TOOL_ERROR = "CANARY-TOOLERROR-8818 card processor password rejected"
AGENT_NAME = "invoice_agent"
AGENT_ID = "invoice-agent-1"
CASES = ("tool", "stream", "model-error", "tool-error", "chat-completions")

_flush: Callable[[], object] = lambda: None  # noqa: E731


def setup() -> None:
    global _flush
    mode = os.environ.get("APP_SETUP", "plain")
    service = os.environ.get("APP_SERVICE", "agent-framework-app")
    if mode == "helper":
        import undenia_agent_framework

        inst = undenia_agent_framework.instrument(
            service_name=service, service_version="1.0.0", timeout=3.0
        )
        _flush = inst.force_flush
        return
    if mode == "plain":
        from agent_framework.observability import configure_otel_providers

        # Agent Framework 1.0 has no service_name parameter: the resource
        # comes from the standard variables in every release.
        os.environ.setdefault("OTEL_SERVICE_NAME", service)
        os.environ.setdefault("OTEL_SERVICE_VERSION", "1.0.0")
        configure_otel_providers()
        return
    from agent_framework.observability import enable_instrumentation
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(
        resource=Resource.create({"service.name": service, "service.version": "1.0.0"})
    )
    delay = 600_000 if mode == "capture" else 5_000
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(timeout=3), schedule_delay_millis=delay)
    )
    trace.set_tracer_provider(provider)
    enable_instrumentation(enable_sensitive_data=True)
    if mode == "capture":
        _flush = provider.force_flush


def _delay() -> None:
    seconds = float(os.environ.get("APP_TOOL_DELAY", "0") or 0)
    if seconds:
        time.sleep(seconds)


@tool
def lookup_invoice(query: str) -> str:
    """Look an invoice up."""
    _delay()
    return f"{TOOL_RESULT} ({len(query)} chars asked)"


@tool
def charge_card(query: str) -> str:
    """Charge the customer's card."""
    _delay()
    raise RuntimeError(TOOL_ERROR)


def agent(client: Any) -> Agent:
    return Agent(
        client=client,
        name=AGENT_NAME,
        id=AGENT_ID,
        instructions=INSTRUCTIONS,
        tools=[lookup_invoice, charge_card],
    )


def responses_client(model: str = "gpt-e2e") -> Any:
    return OpenAIChatClient(
        model=model, api_key=os.environ["OPENAI_API_KEY"], base_url=os.environ["OPENAI_BASE_URL"]
    )


def chat_completions_client() -> Any:
    return OpenAIChatCompletionClient(
        model="gpt-e2e",
        api_key=os.environ["OPENAI_API_KEY"],
        base_url=os.environ["OPENAI_BASE_URL"],
    )


async def run_case(case: str) -> bool:
    """Run one case; ``True`` when the agent answered as expected."""
    if case == "tool":
        result = await agent(responses_client()).run(PROMPT)
        return "CANARY-ANSWER" in result.text
    if case == "stream":
        text = ""
        async for update in agent(responses_client()).run(STREAM_PROMPT, stream=True):
            text += update.text or ""
        return "CANARY-ANSWER" in text
    if case == "model-error":
        try:
            await agent(responses_client("always-fails")).run(FAIL_PROMPT)
        except Exception:
            return True
        return False
    if case == "tool-error":
        result = await agent(responses_client()).run(CHARGE_PROMPT)
        return "CANARY-ANSWER" in result.text
    if case == "chat-completions":
        result = await agent(chat_completions_client()).run(CC_PROMPT)
        return "CANARY-ANSWER" in result.text
    raise ValueError(f"unknown case {case!r}")


async def main() -> int:
    setup()
    wanted = [c for c in os.environ.get("APP_CASES", ",".join(CASES)).split(",") if c]
    started = time.monotonic()
    ok = 0
    for case in wanted:
        if await run_case(case):
            ok += 1
        else:
            print(f"case {case}: unexpected answer", file=sys.stderr)
        _flush()
    elapsed = time.monotonic() - started
    print(json.dumps({"elapsed": elapsed, "ok": ok, "cases": len(wanted)}))
    return 0 if ok == len(wanted) else 1


if __name__ == "__main__":
    code = asyncio.run(main())
    from opentelemetry import trace

    provider = trace.get_tracer_provider()
    shutdown = getattr(provider, "shutdown", None)
    if shutdown is not None:
        shutdown()
    sys.exit(code)
