# SPDX-License-Identifier: Apache-2.0
"""OpenAI client instrumented with OpenInference (Arize), plus a tool span.

OpenInference is also what smolagents, Agno and the OpenAI Agents SDK
instrumentations emit.
"""

from __future__ import annotations

import openai
from openinference.instrumentation.openai import OpenAIInstrumentor
from openinference.semconv.trace import OpenInferenceSpanKindValues, SpanAttributes
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor

provider = TracerProvider(resource=Resource.create({"service.name": "openinference-app"}))
provider.add_span_processor(SimpleSpanProcessor(OTLPSpanExporter()))
trace.set_tracer_provider(provider)
OpenAIInstrumentor().instrument(tracer_provider=provider)
tracer = trace.get_tracer("fixture.agent")
client = openai.OpenAI(max_retries=0)

with tracer.start_as_current_span(
    "agent",
    attributes={
        SpanAttributes.OPENINFERENCE_SPAN_KIND: OpenInferenceSpanKindValues.AGENT.value,
        "agent.name": "researcher",
        SpanAttributes.INPUT_VALUE: "TASK-MARK find alice",
    },
):
    client.chat.completions.create(
        model="gpt-e2e", messages=[{"role": "user", "content": "PROMPT-MARK hello"}]
    )
    with tracer.start_as_current_span(
        "search",
        attributes={
            SpanAttributes.OPENINFERENCE_SPAN_KIND: OpenInferenceSpanKindValues.TOOL.value,
            SpanAttributes.TOOL_NAME: "search",
            SpanAttributes.INPUT_VALUE: '{"q": "TOOL-ARG-MARK"}',
            SpanAttributes.OUTPUT_VALUE: "RESULT-MARK",
        },
    ):
        pass
    client.embeddings.create(model="embed-e2e", input="EMBED-MARK")
provider.shutdown()
