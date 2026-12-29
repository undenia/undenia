# SPDX-License-Identifier: Apache-2.0
"""browser-use in a real browser, a real gateway: no content is in the export.

Skipped without browser-use, a Chrome (``CHROME_PATH``) or the gateway
binaries (``UNDENIA_BIN_DIR``). The end-to-end script (``e2e/run.py``) checks
what is recorded; this property test looks for generated tasks, pages and
answers.
"""

from __future__ import annotations

import html
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "e2e"))

import fake_provider  # noqa: E402
import harness  # noqa: E402

KEY = "provider-key-TEST-0089"
# Printable text on one line; the words around it keep a generated value from
# matching a hash or an id.
TEXT = (
    st.text(
        alphabet=st.characters(codec="utf-8", categories=("L", "N", "P", "S", "Zs")),
        min_size=4,
        max_size=40,
    )
    .filter(lambda s: len(s.strip()) >= 4)
    .map(lambda s: f"secret {' '.join(s.split())} end")
)


@pytest.mark.gateway
def test_no_content_ever_reaches_the_chain() -> None:
    bins = harness.bin_dir()
    if bins is None:
        pytest.skip("undenia-gateway / undenia-verify not built (set UNDENIA_BIN_DIR)")
    if importlib.util.find_spec("browser_use") is None:
        pytest.skip("browser-use not installed")
    port = harness.free_port()
    provider = fake_provider.start(port, KEY)
    gateway = harness.Gateway(bins, port, KEY)
    token = gateway.token("browser-alice")
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("OTEL_")},
        "HOME": str(gateway.work),
        "OPENAI_BASE_URL": f"{gateway.url}/openai/v1",
        "OPENAI_API_KEY": token,
        "OTEL_SERVICE_NAME": "browser-use-tests",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"{gateway.url}/v1/otlp/traces",
        "OTEL_EXPORTER_OTLP_TRACES_HEADERS": f"Authorization=Bearer%20{token}",
        "ANONYMIZED_TELEMETRY": "false",
        "BROWSER_USE_NO_UPDATE_CHECK": "1",
    }
    secrets: list[str] = []

    @settings(max_examples=3, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(task=TEXT, page=TEXT, final=TEXT)
    def one(task: str, page: str, final: str) -> None:
        provider.page, provider.final = html.escape(page), final
        app = [sys.executable, str(ROOT / "e2e" / "app.py")]
        out = subprocess.run(
            app,
            env={**env, "TASK": task},
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert out.returncode == 0, out.stderr
        assert json.loads(out.stdout.splitlines()[-1])["final"] == final
        secrets.extend([task, page, final])

    try:
        with gateway:
            one()
        export = gateway.export()
        rust, py, output = gateway.verify(export)
        assert rust, output
        assert py, output
        declared = harness.declared(harness.events(export), "browser-use-tests")
        assert len(declared) >= 3 * 8
        raw = export.read_bytes()
        for value in secrets:
            assert value.encode() not in raw, value
            assert json.dumps(value).encode() not in raw, value
            assert json.dumps(value, ensure_ascii=False).encode() not in raw, value
    finally:
        gateway.cleanup()
        provider.shutdown()
