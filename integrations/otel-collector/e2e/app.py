# SPDX-License-Identifier: Apache-2.0
"""A service instrumented with OpenTelemetry, as a team runs it behind a Collector.

The OpenAI client is instrumented by ``opentelemetry-instrumentation-openai-v2``
(GenAI semantic conventions); the HTTP request, the agent invocation, a
planning step, a database query and the tool calls are spans written by hand,
as web frameworks and agent frameworks do. Spans leave through the standard
OTLP/HTTP exporter to the team's OpenTelemetry Collector; nothing here knows
about Undenia.

Trace layout (one trace)::

    GET /invoices/{id}            server span, user.email          (not GenAI)
    └── invoke_agent Invoice agent gen_ai.agent.id
        ├── chat gpt-e2e           model call
        ├── chat gpt-e2e           streamed model call
        ├── chat always-fails      failed model call (429)
        ├── plan                   custom step, no GenAI attribute  (not GenAI)
        │   └── chat gpt-e2e       model call below the step
        ├── SELECT invoices        database span, db.query.text     (not GenAI)
        ├── execute_tool lookup_invoice
        ├── execute_tool charge_card  (failed)
        └── embeddings embed-e2e

Environment: ``OPENAI_BASE_URL`` and ``OPENAI_API_KEY`` for the model calls,
``E2E_SERVICE`` for ``service.name``, and the standard ``OTEL_EXPORTER_OTLP_TRACES_*`` variables.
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
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind, Status, StatusCode

PROMPT_TEXT = "PROMPT-MARK-7101 what does alice owe on invoice 77?"
STREAM_PROMPT = "PROMPT-MARK-7102 stream the answer"
PLAN_PROMPT = "PROMPT-MARK-7103 plan the next step"
EMBED_TEXT = "EMBED-MARK-7104 invoice for alice"
TOOL_ARGS = json.dumps({"customer": "alice", "invoice": "ARGS-MARK-7105"})
TOOL_RESULT = json.dumps({"total": 42, "note": "RESULT-MARK-7106"})
TOOL_ERROR = "TOOL-ERROR-MARK-7107 card processor password rejected"
USER_EMAIL = "alice.USER-MARK-7108@example.com"
DB_QUERY = "SELECT total FROM invoices WHERE note = 'DB-MARK-7109'"
AGENT_ID = "asst-collector-007"
AGENT_NAME = "Invoice agent"

# Span names the Undenia pipeline must drop, and the marks only they carry.
NON_GENAI_SPANS = ("GET /invoices/{id}", "plan", "SELECT invoices")
NON_GENAI_MARKS = ("USER-MARK-7108", "DB-MARK-7109")
# Every span of one run: 3 not GenAI, 1 agent, 5 model calls, 2 tool calls.
ALL_SPANS = 11


def main() -> int:
    resource = Resource.create(
        {
            "service.name": os.environ.get("E2E_SERVICE", "collector-e2e"),
            "service.version": "2.3.0",
            "deployment.environment.name": "e2e",
        }
    )
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(timeout=3)))
    trace.set_tracer_provider(provider)
    OpenAIInstrumentor().instrument(tracer_provider=provider)  # type: ignore[no-untyped-call]
    tracer = trace.get_tracer("undenia.e2e.collector", "1.0.0")
    client = openai.OpenAI(max_retries=0, timeout=10)

    started = time.monotonic()
    with (
        tracer.start_as_current_span(
            "GET /invoices/{id}",
            kind=SpanKind.SERVER,
            attributes={
                "http.request.method": "GET",
                "http.route": "/invoices/{id}",
                "user.email": USER_EMAIL,
            },
        ),
        tracer.start_as_current_span(
            f"invoke_agent {AGENT_NAME}",
            attributes={
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.agent.id": AGENT_ID,
                "gen_ai.agent.name": AGENT_NAME,
                "gen_ai.provider.name": "openai",
            },
        ),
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
        if not "".join(c.choices[0].delta.content or "" for c in stream if c.choices):
            raise SystemExit("no streamed answer")
        with contextlib.suppress(openai.RateLimitError):
            client.chat.completions.create(
                model="always-fails", messages=[{"role": "user", "content": PROMPT_TEXT}]
            )
        with tracer.start_as_current_span("plan", attributes={"step.index": 1}):
            client.chat.completions.create(
                model="gpt-e2e", messages=[{"role": "user", "content": PLAN_PROMPT}]
            )
        with tracer.start_as_current_span(
            "SELECT invoices",
            kind=SpanKind.CLIENT,
            attributes={"db.system.name": "postgresql", "db.query.text": DB_QUERY},
        ):
            pass
        with tracer.start_as_current_span(
            "execute_tool lookup_invoice",
            attributes={
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "lookup_invoice",
                "gen_ai.tool.call.id": "call_col_1",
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
                "gen_ai.tool.call.id": "call_col_2",
                "gen_ai.tool.type": "function",
                "gen_ai.tool.call.arguments": TOOL_ARGS,
            },
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            span.record_exception(TimeoutError(TOOL_ERROR))
            span.set_attribute("error.type", "TimeoutError")
            span.set_status(Status(StatusCode.ERROR, TOOL_ERROR))
        client.embeddings.create(model="embed-e2e", input=EMBED_TEXT)

    provider.shutdown()
    print(json.dumps({"seconds": round(time.monotonic() - started, 3)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
