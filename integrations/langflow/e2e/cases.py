# SPDX-License-Identifier: Apache-2.0
"""The documented environment, and the cases every check runs.

:func:`example_env` turns ``examples/langflow.env`` into the environment of
a test Langflow; :func:`run_cases` uploads the flows of :mod:`flows` and runs
the five cases of the story:

1. a model call (Language Model component);
2. a streamed model call (same, ``stream`` on, run with ``?stream=true``:
   Langflow streams the tokens, so the model call streams too);
3. a failed model call (the provider answers 400);
4. an agent with tool calls: an MCP tool, then Langflow's built-in calculator;
5. a failed MCP tool call (the tool raises).

Every prompt holds a canary (``CANARY-<WORD>-<digits>``) the checks look for
in exports and fixtures.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langflow_server import Langflow, LangflowError, answer

PROMPT = "CANARY-PROMPT-1001 summarise the payroll of alice"
STREAM_PROMPT = "CANARY-PROMPT-1002 summarise the payroll of bob"
FAIL_PROMPT = "CANARY-PROMPT-1003 this call fails"
TOOL_PROMPT = "CANARY-PROMPT-1004 what is the status of invoice 77?"
CALC_PROMPT = "CALC CANARY-PROMPT-1005 what is six times seven?"
VOID_PROMPT = "VOID CANARY-PROMPT-1006 cancel invoice 77"
PROMPTS = (PROMPT, STREAM_PROMPT, FAIL_PROMPT, TOOL_PROMPT, CALC_PROMPT, VOID_PROMPT)


EXAMPLE_ENV = Path(__file__).resolve().parents[1] / "examples" / "langflow.env"


def example_env(gateway: str, token: str, service: str) -> dict[str, str]:
    """``examples/langflow.env`` with the gateway's URL, a token and a service name.

    ``gateway`` is the URL of the test gateway (``https://localhost:8443``).
    It replaces ``https://gateway.example.com``; the bare host name (the
    allow list entry) becomes the gateway's host, with ``http://`` in front
    when the test gateway is plain HTTP (Langflow wants the scheme then).
    """
    scheme, _, netloc = gateway.partition("://")
    host = netloc.split(":")[0]
    allowed = host if scheme == "https" else f"{scheme}://{host}"
    out = {}
    for line in EXAMPLE_ENV.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, _, value = line.partition("=")
        value = value.replace("https://gateway.example.com", gateway.rstrip("/"))
        value = value.replace("gateway.example.com", allowed)
        out[name.strip()] = value.replace("<gateway token>", token)
    out["OTEL_SERVICE_NAME"] = service
    return out


@dataclass
class Outcome:
    """What each case answered (text) or the error Langflow returned."""

    answers: dict[str, str] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)


def _run(
    lf: Langflow, out: Outcome, case: str, flow_id: str, text: str, stream: bool = False
) -> None:
    try:
        result: dict[str, Any] = lf.run(flow_id, text, stream=stream)
        out.answers[case] = answer(result)
    except LangflowError as err:
        out.errors[case] = err.body


def run_cases(lf: Langflow, with_mcp: bool = True) -> Outcome:
    """Upload the flows and run the five cases; never raises on a failed run."""
    import flows  # Langflow's own API: only where Langflow is installed

    out = Outcome()
    plain = lf.add_flow(flows.prompt_flow("invoice-prompt"))
    streamed = lf.add_flow(flows.prompt_flow("invoice-prompt-stream", stream=True))
    failing = lf.add_flow(flows.prompt_flow("invoice-prompt-fails", model="always-fails"))
    agent = lf.add_flow(flows.agent_flow(mcp_server="records" if with_mcp else None))
    _run(lf, out, "model", plain, PROMPT)
    _run(lf, out, "stream", streamed, STREAM_PROMPT, stream=True)
    _run(lf, out, "model_error", failing, FAIL_PROMPT)
    _run(lf, out, "tool", agent, TOOL_PROMPT)
    _run(lf, out, "calculator", agent, CALC_PROMPT)
    if with_mcp:
        _run(lf, out, "tool_error", agent, VOID_PROMPT)
    return out
