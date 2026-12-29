# SPDX-License-Identifier: Apache-2.0
"""A failing, slow or refusing gateway never breaks or slows the agent.

The app runs in its own process with the documented setup (batch processor,
OTLP/HTTP exporter), a short batch delay so spans leave while the agent runs,
and an export timeout of 2 s. The agent's own time (``elapsed``, printed by the
app before it flushes) is compared with a run against a healthy endpoint.
"""

from __future__ import annotations

import pytest

import fake_provider
import harness
from conftest import Collector, run_app

SLACK = 1.5  # seconds of noise allowed on a shared CI runner
FAST = {"OTEL_EXPORTER_OTLP_TRACES_TIMEOUT": "2000", "OTEL_BSP_SCHEDULE_DELAY": "50"}


@pytest.fixture(scope="module")
def baseline() -> float:
    provider = fake_provider.start(harness.free_port())
    c = Collector()
    try:
        code, elapsed, _, log = run_app(provider, c.url, "isolation-token", **FAST)
        assert code == 0, log
        assert c.requests, "the healthy endpoint got no span"
        assert all(path == "/v1/otlp/traces" for path, _, _ in c.requests)
        assert all(h.get("authorization") == "Bearer isolation-token" for _, h, _ in c.requests)
    finally:
        c.server.shutdown()
        provider.shutdown()
    return elapsed


@pytest.mark.parametrize(
    ("case", "status", "delay", "extra"),
    [
        ("slow", 200, 3.0, {}),
        ("refused token", 401, 0.0, {}),
        ("server error", 500, 0.0, {}),
        ("unavailable", 503, 0.0, {}),
        (
            "full queue",
            200,
            3.0,
            {"OTEL_BSP_MAX_QUEUE_SIZE": "2", "OTEL_BSP_MAX_EXPORT_BATCH_SIZE": "1"},
        ),
    ],
)
def test_gateway_trouble_never_slows_the_agent(
    provider: fake_provider.Server,
    baseline: float,
    collector: Collector,
    case: str,
    status: int,
    delay: float,
    extra: dict[str, str],
) -> None:
    collector.status, collector.delay = status, delay
    code, elapsed, total, log = run_app(provider, collector.url, "t", **{**FAST, **extra})
    assert code == 0, (case, log)
    assert elapsed < baseline + SLACK, (case, elapsed, baseline)
    assert total < elapsed + 30, (case, total)


def test_unreachable_gateway_never_slows_the_agent(
    provider: fake_provider.Server, baseline: float
) -> None:
    dead = f"http://127.0.0.1:{harness.free_port()}"
    code, elapsed, total, log = run_app(provider, dead, "t", **FAST)
    assert code == 0, log
    assert elapsed < baseline + SLACK
    assert total < elapsed + 30
