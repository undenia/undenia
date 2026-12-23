# SPDX-License-Identifier: Apache-2.0
"""A failing, slow or refusing gateway never breaks or slows the agent.

The Python and TypeScript apps run in their own process with the documented
setup (``StrandsTelemetry().setup_otlp_exporter()`` / ``setupTracer({
exporters: { otlp: true } })``: batch processor, OTLP/HTTP exporter), a short
batch delay so spans leave while the agent runs, and an export timeout of
2 s. The agent's own time (``elapsed``, printed by the app
before it flushes) is compared with a run against a healthy endpoint.
"""

from __future__ import annotations

import json
import os
import shutil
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


TS = ROOT / "typescript"
LANGS = ["py", "ts"]


def command(lang: str) -> list[str]:
    if lang == "py":
        return [sys.executable, str(ROOT / "e2e" / "app.py")]
    node = shutil.which("node")
    if node is None or not (TS / "node_modules").is_dir():
        pytest.skip("TypeScript app not installed (npm ci in typescript/)")
    return [node, str(TS / "app.ts")]


def run(lang: str, provider_url: str, endpoint: str, **extra: str) -> tuple[int, float, float, str]:
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "APP_"))},
        "OPENAI_BASE_URL": provider_url,
        "OPENAI_API_KEY": "fixture-key",
        "OTEL_SERVICE_NAME": "isolation",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"{endpoint}/v1/otlp/traces",
        "OTEL_EXPORTER_OTLP_TRACES_HEADERS": "Authorization=Bearer%20isolation-token",
        # Seconds for OpenTelemetry Python, milliseconds for JavaScript.
        "OTEL_EXPORTER_OTLP_TRACES_TIMEOUT": "2" if lang == "py" else "2000",
        "OTEL_BSP_SCHEDULE_DELAY": "50",
        **extra,
    }
    started = time.monotonic()
    out = subprocess.run(
        command(lang),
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


@pytest.fixture(scope="module", params=LANGS)
def lang(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture(scope="module")
def baseline(lang: str, provider_url: str) -> float:
    c = Collector()
    try:
        code, elapsed, _, log = run(lang, provider_url, c.url)
        assert code == 0, log
        assert c.requests, "the healthy endpoint got no span"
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
    lang: str,
    provider_url: str,
    baseline: float,
    collector: Collector,
    case: str,
    status: int,
    delay: float,
    extra: dict[str, str],
) -> None:
    collector.status, collector.delay = status, delay
    code, elapsed, total, log = run(lang, provider_url, collector.url, **extra)
    assert code == 0, (case, log)
    assert elapsed < baseline + SLACK, (case, elapsed, baseline)
    assert total < elapsed + 30, (case, total)


def test_unreachable_gateway_never_slows_the_agent(
    lang: str, provider_url: str, baseline: float
) -> None:
    dead = f"http://127.0.0.1:{harness.free_port()}"
    code, elapsed, total, log = run(lang, provider_url, dead)
    assert code == 0, log
    assert elapsed < baseline + SLACK
    assert total < elapsed + 30
