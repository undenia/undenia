# SPDX-License-Identifier: Apache-2.0
"""An agent traced by OpenLLMetry, recorded by Undenia.

The setup the guide documents (``docs/.../guides/openllmetry.md``):
``Traceloop.init()`` with an OTLP/HTTP span exporter whose endpoint and
token come from the standard OpenTelemetry variables, pointed at the
OpenTelemetry receiver of ``undenia-gateway``::

    export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
    export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"
    export OTEL_SERVICE_NAME=invoice-service
    python examples/invoice_agent.py

OpenLLMetry records the model calls of the OpenAI client; ``@tool`` records
each tool call and ``@agent`` names the agent on every span below it
(``gen_ai.agent.name``), which the gateway keeps as the declared agent.
Nothing here imports Undenia.
"""

from __future__ import annotations

import json
import os
from typing import Any

import openai
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from traceloop.sdk import Traceloop
from traceloop.sdk.decorators import agent, tool

MODEL = os.environ.get("MODEL_ID", "gpt-4o-mini")
SYSTEM = "You answer billing questions. Be terse."
TOOLS: list[Any] = [
    {
        "type": "function",
        "function": {
            "name": "lookup_invoice",
            "description": "Look an invoice up by customer.",
            "parameters": {
                "type": "object",
                "properties": {"customer": {"type": "string"}, "note": {"type": "string"}},
                "required": ["customer"],
            },
        },
    }
]


def setup_tracing() -> None:
    """Send OpenLLMetry's spans to undenia-gateway.

    ``exporter=`` makes Traceloop export traces only (its metrics and logs
    exporters stay off: the receiver takes traces); the exporter reads its
    endpoint, headers, timeout and compression from the
    ``OTEL_EXPORTER_OTLP_TRACES_*`` variables. Spans leave from Traceloop's
    batch processor, in a background thread.
    """
    Traceloop.init(
        app_name=os.environ.get("OTEL_SERVICE_NAME", "invoice-service"),
        exporter=OTLPSpanExporter(),
        resource_attributes={"service.version": "1.0.0"},
    )


@tool(name="lookup_invoice")
def lookup_invoice(customer: str, note: str = "") -> str:
    """Stand-in for a ledger lookup."""
    return json.dumps({"customer": customer, "total": 42, "currency": "EUR"})


@agent(name="invoice_agent")
def answer(client: openai.OpenAI, question: str) -> str:
    """One question: the model may call ``lookup_invoice`` once, then answers."""
    messages: list[Any] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": question},
    ]
    first = client.chat.completions.create(model=MODEL, messages=messages, tools=TOOLS)
    message = first.choices[0].message
    if not message.tool_calls:
        return message.content or ""
    messages.append(message.model_dump(exclude_none=True))
    for call in message.tool_calls:
        function = getattr(call, "function", None)
        args = json.loads(function.arguments) if function is not None else {}
        messages.append(
            {"role": "tool", "tool_call_id": call.id, "content": lookup_invoice(**args)}
        )
    final = client.chat.completions.create(model=MODEL, messages=messages, tools=TOOLS)
    return final.choices[0].message.content or ""


def flush() -> None:
    """Send the spans still queued (Traceloop also does it at exit)."""
    provider = trace.get_tracer_provider()
    force_flush = getattr(provider, "force_flush", None)
    if force_flush is not None:
        force_flush()


def main() -> None:
    setup_tracing()
    client = openai.OpenAI(max_retries=0)
    print(answer(client, "How much does alice owe on invoice 77?"))
    flush()


if __name__ == "__main__":
    main()
