# SPDX-License-Identifier: Apache-2.0
"""A browser agent whose model calls and tool calls go to undenia-gateway.

browser-use runs on Pydantic AI, which describes each call with OpenTelemetry
spans: ``setup_tracing()`` is all there is to copy.

Environment: ``OTEL_SERVICE_NAME`` and ``OTEL_EXPORTER_OTLP_TRACES_*`` (see the
guide), ``OPENAI_BASE_URL``, ``OPENAI_API_KEY``, ``MODEL_ID`` for the model,
``CHROME_PATH`` for a browser that is not in the usual place.

    python examples/check_invoice.py https://example.com/invoices/77
"""

from __future__ import annotations

import os
import sys

from browser_use import Agent, Browser, ChatOpenAI
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from pydantic_ai import Agent as PydanticAgent
from pydantic_ai.models.instrumented import InstrumentationSettings


def setup_tracing() -> TracerProvider:
    """Send the spans of every agent to the gateway. Call once, before the first run."""
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    PydanticAgent.instrument_all(
        # Screenshots stay out of the spans: they are large, and in clear.
        InstrumentationSettings(tracer_provider=provider, include_binary_content=False)
    )
    return provider


def main(url: str) -> int:
    provider = setup_tracing()
    model = ChatOpenAI(os.environ.get("MODEL_ID", "gpt-4.1"))
    browser = Browser("chromium", executable_path=os.environ.get("CHROME_PATH"))
    agent = Agent(f"Open {url} and say whether the invoice is paid", llm=model, browser=browser)
    result = agent.run_sync(max_steps=10)
    print(result.final_result())
    provider.shutdown()  # sends the spans still in the queue
    return 0 if result.error is None else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
