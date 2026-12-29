# SPDX-License-Identifier: Apache-2.0
"""A real Langflow, headless, set up through its API, through a real undenia-gateway.

The setup is the one ``examples/configure.py`` applies (OpenAI provider and
MCP server stored in Langflow), with the Phoenix tracer exporting to the
gateway's receiver. Model calls reach the fake provider through the LLM
proxy, MCP calls the fake MCP server through the MCP proxy. A Hypothesis
property test then runs flows with generated prompts, answers and tool
arguments, and the export must hold none of them.

Needs Langflow in the environment and the gateway binaries; skipped otherwise.
Tests run in file order: the last one exports the journal.
"""

from __future__ import annotations

import string
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import cases
import configure
import fake_mcp
import fake_provider
import flows
import harness
from conftest import PROVIDER_KEY, reset
from langflow_server import Langflow, LangflowError, answer

pytestmark = [pytest.mark.langflow, pytest.mark.gateway]

SERVICE = "langflow-live"


@dataclass
class Live:
    gw: harness.Gateway
    lf: Langflow
    provider: fake_provider.Server
    token: str
    agent_flow: str = ""
    outcome: cases.Outcome | None = None
    generated: list[str] = field(default_factory=list)


@pytest.fixture(scope="module")
def live(bins: Path, provider: fake_provider.Server, mcp_port: int) -> Iterator[Live]:
    reset(provider)
    gw = harness.Gateway(
        bins, provider_port=provider.server_address[1], provider_key=PROVIDER_KEY, mcp_port=mcp_port
    )
    with gw:
        token = gw.token(SERVICE)
        lf = Langflow(
            env={
                "PHOENIX_COLLECTOR_ENDPOINT": f"{gw.url}/v1/otlp/traces#",
                "PHOENIX_API_KEY": token,
                "ARIZE_PHOENIX_BATCH": "true",
                "OTEL_BSP_SCHEDULE_DELAY": "500",
                "OTEL_SERVICE_NAME": SERVICE,
                "LANGFLOW_SSRF_ALLOWED_HOSTS": "127.0.0.1",
                "LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS": "http://127.0.0.1",
            }
        )
        with lf:
            yield Live(gw, lf, provider, token)
        lf.cleanup()
    gw.cleanup()


def test_configure_through_the_langflow_api(live: Live) -> None:
    done = configure.configure(
        configure.Langflow(live.lf.url, live.lf.api_key), live.gw.url, live.token, ["records"], True
    )
    assert len(done) == 2
    # Running it again updates in place.
    configure.configure(
        configure.Langflow(live.lf.url, live.lf.api_key), live.gw.url, live.token, ["records"], True
    )
    # Langflow checked the key with one model call through the gateway.
    assert len(live.provider.calls) >= 1


def test_the_five_cases(live: Live) -> None:
    out = cases.run_cases(live.lf)
    live.outcome = out
    assert set(out.answers) == {"model", "stream", "tool", "calculator", "tool_error"}, out.errors
    assert set(out.errors) == {"model_error"}
    assert all(a == fake_provider.ANSWER_TEXT for a in out.answers.values())
    offered = [{t["function"]["name"] for t in c.get("tools") or []} for c in live.provider.calls]
    assert {"lookup_invoice", "void_invoice", "evaluate_expression"} in offered


def test_a_failed_model_call_surfaces_as_an_error(live: Live) -> None:
    assert live.outcome is not None
    assert "model refused" in live.outcome.errors["model_error"]


TEXT = st.text(alphabet=string.ascii_letters + string.digits, min_size=16, max_size=40)


@settings(max_examples=8, deadline=None, suppress_health_check=list(HealthCheck), derandomize=True)
@given(prompt=TEXT, reply=TEXT, args=TEXT)
def test_property_generated_content_never_leaves_in_clear(
    live: Live, prompt: str, reply: str, args: str
) -> None:
    if not live.agent_flow:
        live.agent_flow = live.lf.add_flow(flows.agent_flow("property-agent"))
    prompt, reply, args = f"P{prompt}", f"R{reply}", f"A{args}"
    live.provider.state.update(answer=reply, args={"invoice": args})
    try:
        out = live.lf.run(live.agent_flow, prompt)
    finally:
        reset(live.provider)
    assert answer(out) == reply
    live.generated += [prompt, reply, args]


def test_unknown_flow_is_an_error(live: Live) -> None:
    with pytest.raises(LangflowError) as err:
        live.lf.run("00000000-0000-0000-0000-000000000000", "x")
    assert err.value.status in (400, 404)


def test_export(live: Live) -> None:
    time.sleep(2)  # the tracer's batch processor (500 ms here)
    live.lf.stop()
    export = live.gw.export()
    rust, py, output = live.gw.verify(export)
    assert rust, output
    assert py, output
    evts = harness.events(export)
    raw = export.read_bytes()
    observed = [
        e for e in evts if e["kind"].startswith(("llm.", "mcp.")) and "source" not in e["data"]
    ]
    declared = harness.declared(evts, via=SERVICE)

    # Observed by the proxies, attributed to the token's agent.
    assert {e["agent"]["id"] for e in observed} == {SERVICE}
    results = Counter(
        (e["data"]["tool"], e["data"]["status"]) for e in observed if e["kind"] == "mcp.result"
    )
    assert results[("lookup_invoice", "ok")] >= 9  # one per agent run, property runs included
    assert results[("void_invoice", "tool_error")] >= 1
    status = Counter(e["data"]["status"] for e in observed if e["kind"] == "llm.response")
    assert status[400] >= 1

    # Declared by the tracer: the built-in calculator, and the MCP calls again.
    tools = Counter(
        (e["data"]["server"], e["data"]["tool"]) for e in declared if e["kind"] == "mcp.call"
    )
    assert tools[(f"{SERVICE}:local", "evaluate_expression")] == 1
    assert tools[(f"{SERVICE}:local", "lookup_invoice")] >= 9

    # Nothing in clear: generated content, fixed canaries, token, provider key.
    assert len(live.generated) == 3 * 8
    needles: list[str] = [
        *live.generated,
        *cases.PROMPTS,
        flows.SYSTEM_PROMPT,
        fake_provider.ANSWER_TEXT,
        fake_mcp.RESULT_TEXT,
        fake_mcp.ERROR_TEXT,
        live.token,
        PROVIDER_KEY,
    ]
    for needle in needles:
        assert needle.encode() not in raw, needle[:20]
