# SPDX-License-Identifier: Apache-2.0
"""A failing, slow or refusing gateway never breaks or slows the agent.

The app runs in its own process with the documented setup
(``Traceloop.init(exporter=OTLPSpanExporter())``: Traceloop's batch
processor, OTLP/HTTP exporter), a short batch delay so spans leave while the
agent runs, and an export timeout of 2 s. The agent's own time (``elapsed``,
printed by the app before it flushes) is compared with a run against a
healthy endpoint.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator

import pytest

import fake_provider
import harness
from conftest import ROOT, Collector

SLACK = 1.5  # seconds of noise allowed on a shared CI runner


@pytest.fixture(scope="module")
def provider_url() -> Iterator[str]:
    server = fake_provider.start(harness.free_port())
    yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    server.shutdown()


def run(provider_url: str, endpoint: str, **extra: str) -> tuple[int, float, float, str]:
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "TRACELOOP_"))},
        "OPENAI_BASE_URL": provider_url,
        "OPENAI_API_KEY": "fixture-key",
        "MODEL_ID": "gpt-e2e",
        "OTEL_SERVICE_NAME": "isolation",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"{endpoint}/v1/otlp/traces",
        "OTEL_EXPORTER_OTLP_TRACES_HEADERS": "Authorization=Bearer%20isolation-token",
        "OTEL_EXPORTER_OTLP_TRACES_TIMEOUT": "2",
        "OTEL_BSP_SCHEDULE_DELAY": "50",
        **extra,
    }
    started = time.monotonic()
    out = subprocess.run(
        [sys.executable, str(ROOT / "e2e" / "app.py")],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    total = time.monotonic() - started
    elapsed = float("inf")
    for line in out.stdout.splitlines():
        if line.startswith("{"):
            elapsed = float(json.loads(line)["elapsed"])
    return out.returncode, elapsed, total, out.stdout + out.stderr


@pytest.fixture(scope="module")
def baseline(provider_url: str) -> float:
    c = Collector()
    try:
        code, elapsed, _, log = run(provider_url, c.url)
        assert code == 0, log
        assert c.requests, "the healthy endpoint got no span"
        assert all(path == "/v1/otlp/traces" for path, _, _ in c.requests)
        assert all(
            {k.lower(): v for k, v in h.items()}.get("authorization") == "Bearer isolation-token"
            for _, h, _ in c.requests
        )
    finally:
        c.server.shutdown()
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
    provider_url: str,
    baseline: float,
    collector: Collector,
    case: str,
    status: int,
    delay: float,
    extra: dict[str, str],
) -> None:
    collector.status, collector.delay = status, delay
    code, elapsed, total, log = run(provider_url, collector.url, **extra)
    assert code == 0, (case, log)
    assert elapsed < baseline + SLACK, (case, elapsed, baseline)
    assert total < elapsed + 30, (case, total)


def test_unreachable_gateway_never_slows_the_agent(provider_url: str, baseline: float) -> None:
    dead = f"http://127.0.0.1:{harness.free_port()}"
    code, elapsed, total, log = run(provider_url, dead)
    assert code == 0, log
    assert elapsed < baseline + SLACK
    assert total < elapsed + 30
