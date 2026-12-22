# SPDX-License-Identifier: Apache-2.0
"""A small agent instrumented with OpenTelemetry, as a team would run it.

The OpenAI client is instrumented by ``opentelemetry-instrumentation-openai-v2``
(GenAI semantic conventions); the agent invocation and the tool calls are
spans written by hand, as agent frameworks do. Spans leave through the
standard OTLP/HTTP exporter; nothing here knows about Undenia except the
exporter's endpoint and headers, set through the standard environment
variables:

    OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://<gateway>/v1/otlp/traces
    OTEL_EXPORTER_OTLP_TRACES_HEADERS=Authorization=Bearer%20<gateway token>

Environment of this script: ``OPENAI_BASE_URL`` and ``OPENAI_API_KEY`` for
the model calls, ``E2E_SERVICE`` for ``service.name``, ``E2E_SIMPLE=1`` to
export each span on its own (fixture capture).
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time

import openai
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.openai_v2 import OpenAIInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
from opentelemetry.trace import Status, StatusCode

PROMPT_TEXT = "PROMPT-MARK-9031 what does alice owe on invoice 77?"
STREAM_PROMPT = "PROMPT-MARK-9032 stream the answer"
EMBED_TEXT = "EMBED-MARK-9033 invoice for alice"
TOOL_ARGS = json.dumps({"customer": "alice", "invoice": "ARGS-MARK-9034"})
TOOL_RESULT = json.dumps({"total": 42, "note": "RESULT-MARK-9035"})
TOOL_ERROR = "TOOL-ERROR-MARK-9036 database password rejected"
AGENT_ID = "asst-e2e-007"
AGENT_NAME = "Invoice agent"


def main() -> int:
    resource = Resource.create(
        {"service.name": os.environ.get("E2E_SERVICE", "otel-e2e"), "service.version": "1.0.0"}
    )
    provider = TracerProvider(resource=resource)
    exporter = OTLPSpanExporter(timeout=3)
    if os.environ.get("E2E_SIMPLE") == "1":
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    else:
        provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    OpenAIInstrumentor().instrument(tracer_provider=provider)  # type: ignore[no-untyped-call]
    tracer = trace.get_tracer("undenia.e2e.agent", "1.0.0")
    client = openai.OpenAI(max_retries=0, timeout=10)

    started = time.monotonic()
    with tracer.start_as_current_span(
        f"invoke_agent {AGENT_NAME}",
        attributes={
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.id": AGENT_ID,
            "gen_ai.agent.name": AGENT_NAME,
            "gen_ai.provider.name": "openai",
        },
    ):
        answer = client.chat.completions.create(
            model="gpt-e2e", messages=[{"role": "user", "content": PROMPT_TEXT}]
        )
        if not answer.choices[0].message.content:
            raise SystemExit("no answer")
        stream = client.chat.completions.create(
            model="gpt-e2e",
            messages=[{"role": "user", "content": STREAM_PROMPT}],
            stream=True,
            stream_options={"include_usage": True},
        )
        streamed = "".join(c.choices[0].delta.content or "" for c in stream if c.choices)
        if not streamed:
            raise SystemExit("no streamed answer")
        with contextlib.suppress(openai.RateLimitError):
            client.chat.completions.create(
                model="always-fails", messages=[{"role": "user", "content": PROMPT_TEXT}]
            )
        with tracer.start_as_current_span(
            "execute_tool lookup_invoice",
            attributes={
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "lookup_invoice",
                "gen_ai.tool.call.id": "call_e2e_1",
                "gen_ai.tool.type": "function",
                "gen_ai.tool.call.arguments": TOOL_ARGS,
            },
        ) as span:
            span.set_attribute("gen_ai.tool.call.result", TOOL_RESULT)
        with tracer.start_as_current_span(
            "execute_tool charge_card",
            attributes={
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "charge_card",
                "gen_ai.tool.call.id": "call_e2e_2",
                "gen_ai.tool.type": "function",
                "gen_ai.tool.call.arguments": TOOL_ARGS,
            },
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            error = TimeoutError(TOOL_ERROR)
            span.record_exception(error)
            span.set_attribute("error.type", "TimeoutError")
            span.set_status(Status(StatusCode.ERROR, TOOL_ERROR))
        client.embeddings.create(model="embed-e2e", input=EMBED_TEXT)

    provider.shutdown()
    print(json.dumps({"seconds": round(time.monotonic() - started, 3)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
