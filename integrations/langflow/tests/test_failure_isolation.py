# SPDX-License-Identifier: Apache-2.0
"""A slow, failing or unreachable gateway never breaks a flow, and with batch export never slows it.

Langflow's Phoenix tracer exports to a fake OTLP endpoint whose answer
(status, delay) the tests change while one Langflow server keeps running.
With ``ARIZE_PHOENIX_BATCH=true`` (the documented setup) a gateway that
answers in 3 s leaves the run time unchanged; without it every span is
exported in the flow's path and the same gateway slows each run by seconds,
which is why the guide requires the setting. Errors (401, 429, 500, 503) and
a closed port never fail a run.
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Iterator

import pytest

import cases
import fake_provider
import flows
from conftest import PROVIDER_KEY, Collector, reset
from langflow_server import Langflow, answer

pytestmark = pytest.mark.langflow

SLOW = 3.0


class Rig:
    def __init__(self, lf: Langflow, collector: Collector, flow: str) -> None:
        self.lf, self.collector, self.flow = lf, collector, flow

    def timed(self, runs: int = 3) -> float:
        """Median wall time of ``runs`` runs of the prompt flow; each must answer."""
        times = []
        for _ in range(runs):
            started = time.monotonic()
            out = self.lf.run(self.flow, cases.PROMPT)
            times.append(time.monotonic() - started)
            assert answer(out) == fake_provider.ANSWER_TEXT
        return statistics.median(times)


def _rig(provider: fake_provider.Server, batch: bool) -> Iterator[Rig]:
    reset(provider)
    collector = Collector()
    env = {
        "PHOENIX_COLLECTOR_ENDPOINT": f"{collector.url}/v1/otlp/traces#",
        "PHOENIX_API_KEY": "tracer-token-test",
        "OTEL_SERVICE_NAME": "isolation",
        "LANGFLOW_SSRF_ALLOWED_HOSTS": "127.0.0.1",
        "LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS": "http://127.0.0.1",
    }
    if batch:
        env |= {"ARIZE_PHOENIX_BATCH": "true", "OTEL_BSP_SCHEDULE_DELAY": "200"}
    lf = Langflow(env=env)
    with lf:
        port = provider.server_address[1]
        lf.add_variable("OPENAI_BASE_URL", f"http://127.0.0.1:{port}/v1", "Generic")
        lf.add_variable("OPENAI_API_KEY", PROVIDER_KEY)
        yield Rig(lf, collector, lf.add_flow(flows.prompt_flow()))
    lf.cleanup()
    collector.close()


@pytest.fixture(scope="module")
def batched(provider: fake_provider.Server) -> Iterator[Rig]:
    yield from _rig(provider, batch=True)


@pytest.fixture(scope="module")
def simple(provider: fake_provider.Server) -> Iterator[Rig]:
    yield from _rig(provider, batch=False)


def test_spans_reach_the_receiver_path_with_the_token(batched: Rig) -> None:
    batched.timed(1)
    time.sleep(1.5)
    assert batched.collector.requests, "no span exported"
    for path, headers, _ in batched.collector.requests:
        # The "#" of the documented endpoint turns the tracer's /v1/traces into a fragment.
        assert path == "/v1/otlp/traces"
        lowered = {k.lower(): v for k, v in headers.items()}
        assert lowered["authorization"] == "Bearer tracer-token-test"


def test_a_slow_gateway_does_not_slow_batched_flows(batched: Rig) -> None:
    batched.collector.delay = 0.0
    baseline = batched.timed()
    batched.collector.delay = SLOW
    try:
        slow = batched.timed()
    finally:
        batched.collector.delay = 0.0
    assert slow < baseline + 1.0, (baseline, slow)


@pytest.mark.parametrize("status", [401, 429, 500, 503])
def test_gateway_errors_never_fail_a_flow(batched: Rig, status: int) -> None:
    batched.collector.status = status
    try:
        batched.timed(2)
    finally:
        batched.collector.status = 200


def test_without_batch_export_a_slow_gateway_slows_every_run(simple: Rig) -> None:
    """Why the guide requires ARIZE_PHOENIX_BATCH=true (measured, not a promise)."""
    simple.collector.delay = 0.0
    baseline = simple.timed(2)
    simple.collector.delay = SLOW
    try:
        slow = simple.timed(2)
    finally:
        simple.collector.delay = 0.0
    assert slow > baseline + SLOW, (baseline, slow)


def test_an_unreachable_gateway_never_fails_a_flow(simple: Rig, batched: Rig) -> None:
    # Last for both servers: the endpoint stays closed.
    for rig in (batched, simple):
        rig.collector.close()
        rig.timed(2)
