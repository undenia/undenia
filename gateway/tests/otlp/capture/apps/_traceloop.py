# SPDX-License-Identifier: Apache-2.0
"""OpenLLMetry (Traceloop SDK) set up as the Undenia guide documents it.

``Traceloop.init()`` with an explicit OTLP/HTTP span exporter: its endpoint
and headers come from the standard ``OTEL_EXPORTER_OTLP_TRACES_*`` variables
(the gateway's ``/v1/otlp/traces`` in production, the capture server here).
Passing ``exporter=`` also turns Traceloop's metrics and logs exporters off,
which the receiver does not take. Spans leave through Traceloop's batch
processor (``disable_batch=False``, the default).

Every app runs the same four cases against the fake provider, inside one
``@agent(name="invoice_agent")`` span (Traceloop copies the agent name onto
every span below it as ``gen_ai.agent.name``):

1. a model call that asks for the ``lookup_invoice`` tool, the tool call,
   and the model call that answers;
2. the same, streamed;
3. a failed model call (HTTP 400 for the model ``gpt-e2e-fail``);
4. a failed tool call (the tool raises; the error goes back to the model,
   which answers).

That is seven model calls (one failed) and three tool calls (one failed).
"""

from __future__ import annotations

import os

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from traceloop.sdk import Traceloop

MODEL = "gpt-e2e"
FAIL_MODEL = "gpt-e2e-fail"
SYSTEM = "CANARY-SYSTEM-7501 be terse"
PROMPT = "CANARY-PROMPT-7502 what does the customer owe?"
RESULT = "CANARY-RESULT-7503"
TOOL_ERROR = "CANARY-TOOLERROR-7504 ledger offline"


def init(app_name: str) -> None:
    Traceloop.init(
        app_name=app_name,
        exporter=OTLPSpanExporter(),
        resource_attributes={"service.version": "1.0.0"},
    )


def provider_root() -> str:
    """The fake provider's address without ``/v1`` (Anthropic's base URL)."""
    return os.environ["OPENAI_BASE_URL"].removesuffix("/v1")


def shutdown() -> None:
    provider = trace.get_tracer_provider()
    shutdown_fn = getattr(provider, "shutdown", None)
    if shutdown_fn is not None:
        shutdown_fn()
