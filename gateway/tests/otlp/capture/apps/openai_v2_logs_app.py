# SPDX-License-Identifier: Apache-2.0
"""OpenAI client instrumented with ``opentelemetry-instrumentation-openai-v2``,
default conventions: prompts and completions leave as OTLP **log events**
(``gen_ai.user.message``, ``gen_ai.choice``...), not on the spans.

Traces and logs are exported with the standard OTLP exporters over the
protocol of ``OTEL_EXPORTER_OTLP_PROTOCOL`` (``grpc`` or ``http/protobuf``).
The app also writes one ``execute_tool`` span by hand whose arguments are a
``gen_ai.tool.message`` log event with known attributes and body, so that a
check can recompute the documented hash exactly. The logger provider is
shut down first, so log records reach the receiver before their spans.

Environment: ``OPENAI_BASE_URL``, ``OTEL_EXPORTER_OTLP_*``, ``APP_SERVICE``.
"""

from __future__ import annotations

import json
import os

import openai
from opentelemetry import trace
from opentelemetry._logs import LogRecord, get_logger, set_logger_provider
from opentelemetry.instrumentation.openai_v2 import OpenAIInstrumentor
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

PROMPT = "CANARY-PROMPT-8101 what does the customer owe?"
STREAM_PROMPT = "CANARY-PROMPT-8102 stream the answer"
TOOL_ARGS = json.dumps({"query": "CANARY-TOOLARG-8103"})
TOOL_LOG_BODY = {"content": TOOL_ARGS, "id": "call_logs_1"}
TOOL_LOG_ATTRIBUTES = {"gen_ai.system": "openai"}

if os.environ.get("OTEL_EXPORTER_OTLP_PROTOCOL") == "grpc":
    from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
else:
    from opentelemetry.exporter.otlp.proto.http._log_exporter import (  # type: ignore[assignment]
        OTLPLogExporter,
    )
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # type: ignore[assignment]
        OTLPSpanExporter,
    )


def main() -> None:
    resource = Resource.create(
        {"service.name": os.environ.get("APP_SERVICE", "logs-app"), "service.version": "1.0.0"}
    )
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(tracer_provider)
    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter()))
    set_logger_provider(logger_provider)
    OpenAIInstrumentor().instrument(  # type: ignore[no-untyped-call]
        tracer_provider=tracer_provider, logger_provider=logger_provider
    )
    tracer = trace.get_tracer("logs.app", "1.0.0")
    logger = get_logger("logs.app", "1.0.0", logger_provider=logger_provider)
    client = openai.OpenAI(max_retries=0, timeout=10)

    with tracer.start_as_current_span(
        "invoke_agent invoice_agent",
        attributes={
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": "invoice_agent",
        },
    ):
        answer = client.chat.completions.create(
            model="gpt-e2e", messages=[{"role": "user", "content": PROMPT}]
        )
        if "CANARY-ANSWER" not in (answer.choices[0].message.content or ""):
            raise SystemExit("unexpected answer")
        stream = client.chat.completions.create(
            model="gpt-e2e",
            messages=[{"role": "user", "content": STREAM_PROMPT}],
            stream=True,
            stream_options={"include_usage": True},
        )
        if "CANARY-ANSWER" not in "".join(
            c.choices[0].delta.content or "" for c in stream if c.choices
        ):
            raise SystemExit("unexpected streamed answer")
        with tracer.start_as_current_span(
            "execute_tool lookup_invoice",
            attributes={
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "lookup_invoice",
                "gen_ai.tool.call.id": "call_logs_1",
            },
        ):
            logger.emit(
                LogRecord(
                    event_name="gen_ai.tool.message",
                    body=TOOL_LOG_BODY,
                    attributes=TOOL_LOG_ATTRIBUTES,
                )
            )
    logger_provider.shutdown()
    tracer_provider.shutdown()


if __name__ == "__main__":
    main()
