# SPDX-License-Identifier: Apache-2.0
"""The smallest Strands Agents app recorded by Undenia.

One agent, one tool. Strands' own OpenTelemetry spans go to the OTLP receiver
of undenia-gateway; the gateway hashes their content, chains and signs one
declared event per model call and per tool call. No Undenia package is needed.

Environment:

* ``UNDENIA_GATEWAY_URL`` — the gateway's agent listener (``https://...``);
* ``UNDENIA_TOKEN`` — a gateway token (``undenia-gateway token --agent ...``);
* ``OPENAI_BASE_URL`` / ``OPENAI_API_KEY`` — the model. Point them at the
  gateway's LLM proxy (``$UNDENIA_GATEWAY_URL/openai/v1`` and the same token)
  to have the model calls observed and signed by the gateway as well.
"""

from __future__ import annotations

import os

from opentelemetry.exporter.otlp.proto.http import Compression
from strands import Agent, tool
from strands.models.openai import OpenAIModel
from strands.telemetry import StrandsTelemetry

# 1. Send Strands' spans to the gateway. The token goes in a header, never in
#    the URL. Spans leave from a background thread (batch processor): a slow
#    or unreachable gateway never blocks the agent.
telemetry = StrandsTelemetry().setup_otlp_exporter(
    endpoint=f"{os.environ['UNDENIA_GATEWAY_URL']}/v1/otlp/traces",
    headers={"Authorization": f"Bearer {os.environ['UNDENIA_TOKEN']}"},
    compression=Compression.Gzip,
    timeout=5,
)


@tool
def lookup_invoice(customer: str, note: str) -> str:
    """Look up what a customer owes.

    Args:
        customer: the customer.
        note: a note for the lookup.
    """
    return f"{customer} owes 42 on invoice 77"


agent = Agent(
    model=OpenAIModel(
        client_args={
            "api_key": os.environ["OPENAI_API_KEY"],
            "base_url": os.environ["OPENAI_BASE_URL"],
        },
        model_id=os.environ.get("MODEL_ID", "gpt-4.1-mini"),
    ),
    name="invoice_agent",
    system_prompt="Answer tersely.",
    tools=[lookup_invoice],
    callback_handler=None,
    # 2. Name the agent on every span (model and tool calls included), so that
    #    each event says which agent it claims to come from.
    trace_attributes={
        "gen_ai.agent.id": "invoice-agent-1",
        "gen_ai.agent.name": "invoice_agent",
    },
)


def main() -> None:
    print(agent("What does alice owe?"))
    # 3. Flush the spans still queued before the process exits.
    telemetry.tracer_provider.shutdown()


if __name__ == "__main__":
    main()
