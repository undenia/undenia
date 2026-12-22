# SPDX-License-Identifier: Apache-2.0
"""OpenTelemetry SDK set up as a team would: OTLP/HTTP exporter, batch processor.

The endpoint comes from the standard ``OTEL_EXPORTER_OTLP_*`` variables that
``capture.py`` sets; nothing here knows about Undenia.
"""

from __future__ import annotations

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor


def setup(service: str) -> TracerProvider:
    provider = TracerProvider(
        resource=Resource.create({"service.name": service, "service.version": "1.0.0"})
    )
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    return provider
