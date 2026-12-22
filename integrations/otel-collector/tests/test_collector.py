# SPDX-License-Identifier: Apache-2.0
"""Integration tests against the real Collector and the real gateway.

Need ``OTELCOL_BIN`` (path to the official otelcol-contrib binary, see
e2e/install_otelcol.sh) and ``UNDENIA_BIN_DIR`` (folder with undenia-gateway
and undenia-verify); skipped otherwise. ``HELM_BIN`` and ``HELM_CHART`` (the
opentelemetry-collector chart archive) add the Helm rendering check.
No network: everything listens on loopback, no model provider is called.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import checks
import harness
from tests.conftest import ROOT

OTELCOL = os.environ.get("OTELCOL_BIN", "")
BIN_DIR = os.environ.get("UNDENIA_BIN_DIR", "")

pytestmark = [
    pytest.mark.collector,
    pytest.mark.skipif(not (OTELCOL and BIN_DIR), reason="OTELCOL_BIN and UNDENIA_BIN_DIR not set"),
]

CONFIG = ROOT / "config"
SERVICE = "property-app"


def validate(*configs: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    args = [OTELCOL, "validate"] + [a for c in configs for a in ("--config", str(c))]
    full = {
        **os.environ,
        "UNDENIA_ENDPOINT": "https://gateway.example.com",
        "UNDENIA_TOKEN": "placeholder",
        "MY_POD_IP": "127.0.0.1",
        **(env or {}),
    }
    return subprocess.run(args, capture_output=True, text=True, env=full, check=False)


def test_every_documented_combination_validates(tmp_path: Path) -> None:
    existing = harness.existing_config(tmp_path / "existing.yaml", 1, 2, tmp_path / "b.jsonl")
    for combo in (
        (existing, CONFIG / "undenia.yaml"),
        (existing, CONFIG / "undenia.yaml", CONFIG / "undenia-whole-traces.yaml"),
        (CONFIG / "standalone.yaml", CONFIG / "undenia.yaml"),
        (CONFIG / "standalone.yaml", CONFIG / "undenia.yaml", CONFIG / "undenia-whole-traces.yaml"),
    ):
        result = validate(*combo)
        assert result.returncode == 0, (combo, result.stderr)


def test_the_overlay_alone_is_refused(tmp_path: Path) -> None:
    """undenia-whole-traces.yaml needs undenia.yaml (batch and exporter)."""
    existing = harness.existing_config(tmp_path / "existing.yaml", 1, 2, tmp_path / "b.jsonl")
    assert validate(existing, CONFIG / "undenia-whole-traces.yaml").returncode != 0


@pytest.mark.skipif(
    not (os.environ.get("HELM_BIN") and os.environ.get("HELM_CHART")),
    reason="HELM_BIN and HELM_CHART not set",
)
def test_helm_values_render_a_valid_configuration(tmp_path: Path) -> None:
    rendered = subprocess.run(
        [
            os.environ["HELM_BIN"],
            "template",
            "otel",
            os.environ["HELM_CHART"],
            "-f",
            str(ROOT / "helm" / "values.yaml"),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    docs = [d for d in yaml.safe_load_all(rendered) if d]
    relay = next(d for d in docs if d["kind"] == "ConfigMap")["data"]["relay"]
    path = tmp_path / "relay.yaml"
    path.write_text(relay)
    result = validate(path)
    assert result.returncode == 0, result.stderr
    cfg = yaml.safe_load(relay)
    assert "traces/undenia" in cfg["service"]["pipelines"]
    assert "traces" in cfg["service"]["pipelines"], "the chart's own pipeline is kept"
    container = next(d for d in docs if d["kind"] == "Deployment")["spec"]["template"]["spec"][
        "containers"
    ][0]
    assert container["image"].startswith("otel/opentelemetry-collector-contrib:")
    env = {e["name"]: e for e in container["env"]}
    assert env["UNDENIA_TOKEN"]["valueFrom"]["secretKeyRef"]["name"] == "undenia-collector"


# --- Property: no content in clear, whatever the content ----------------------


class Chain:
    """One gateway and one Collector (config/undenia.yaml) for the module."""

    def __init__(self, work: Path) -> None:
        self.work = work
        self.gw = harness.Gateway(Path(BIN_DIR), work, harness.free_port(), "unused-key")
        self.gw.setup()
        self.token = self.gw.token()
        self.gw.start()
        self.col = harness.Collector(f"bin:{OTELCOL}", work, "property", self.gw.url, self.token)
        self.col.start()
        self.contents: list[str] = []
        self.calls = 0
        self.tools = 0

    def post(self, body: dict[str, Any]) -> float:
        req = urllib.request.Request(
            self.col.otlp_url,
            data=json.dumps(body).encode(),
            headers={"content-type": "application/json"},
        )
        started = time.monotonic()
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert resp.status == 200
        return time.monotonic() - started

    def close(self) -> bytes:
        time.sleep(6)  # batch/undenia timeout
        self.col.stop()
        self.gw.stop()
        return self.gw.export()


@pytest.fixture(scope="module")
def chain(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Chain]:
    c = Chain(tmp_path_factory.mktemp("chain"))
    yield c
    c.col.stop()
    c.gw.stop()


def attr(key: str, value: str) -> dict[str, Any]:
    return {"key": key, "value": {"stringValue": value}}


def span(name: str, attrs: list[dict[str, Any]], trace_id: str, parent: str = "") -> dict[str, Any]:
    now = time.time_ns()
    return {
        "traceId": trace_id,
        "spanId": os.urandom(8).hex(),
        "parentSpanId": parent,
        "name": name,
        "kind": 3,
        "startTimeUnixNano": str(now - 1_000_000),
        "endTimeUnixNano": str(now),
        "attributes": attrs,
    }


def request(contents: list[str]) -> tuple[dict[str, Any], int, int]:
    """An OTLP JSON request with each content string in every place content can be."""
    trace_id = os.urandom(16).hex()
    spans = []
    calls = tools = 0
    for c in contents:
        messages = json.dumps([{"role": "user", "parts": [{"type": "text", "content": c}]}])
        chat = span(
            "chat model",
            [
                attr("gen_ai.operation.name", "chat"),
                attr("gen_ai.provider.name", "openai"),
                attr("gen_ai.request.model", "m"),
                attr("gen_ai.input.messages", messages),
                attr("gen_ai.output.messages", messages),
                attr("gen_ai.system_instructions", c),
                attr("user.email", c),
                attr("url.full", f"https://example.com/?q={c}"),
            ],
            trace_id,
        )
        chat["events"] = [
            {
                "name": "exception",
                "timeUnixNano": chat["endTimeUnixNano"],
                "attributes": [attr("exception.type", "ValueError"), attr("exception.message", c)],
            }
        ]
        chat["status"] = {"code": 2, "message": c}
        tool = span(
            "execute_tool t",
            [
                attr("gen_ai.operation.name", "execute_tool"),
                attr("gen_ai.tool.name", "t"),
                attr("gen_ai.tool.call.arguments", json.dumps({"q": c})),
                attr("gen_ai.tool.call.result", c),
            ],
            trace_id,
        )
        other = span("GET /x", [attr("http.route", "/x"), attr("enduser.id", c)], trace_id)
        spans += [chat, tool, other]
        calls += 1
        tools += 1
    body = {
        "resourceSpans": [
            {
                "resource": {"attributes": [attr("service.name", SERVICE)]},
                "scopeSpans": [{"scope": {"name": "property"}, "spans": spans}],
            }
        ]
    }
    return body, calls, tools


CONTENT = st.text(min_size=1, max_size=60)


@settings(
    max_examples=12,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(st.lists(CONTENT, min_size=1, max_size=4))
def test_property_content_sent_through_the_collector(chain: Chain, texts: list[str]) -> None:
    # A unique prefix makes each string impossible to find by coincidence.
    contents = [f"C{len(chain.contents) + i:03d}-{t}" for i, t in enumerate(texts)]
    body, calls, tools = request(contents)
    assert chain.post(body) < 5
    chain.contents += contents
    chain.calls += calls
    chain.tools += tools


def test_property_nothing_in_clear_in_the_chain(chain: Chain) -> None:
    assert chain.contents, "the property test ran first"
    raw = chain.close()
    export = chain.work / "export.jsonl"
    export.write_bytes(raw)
    rust_ok, py_ok, out = chain.gw.verify(export)
    assert rust_ok and py_ok, out
    text = raw.decode()
    for c in chain.contents:
        assert c not in text
        assert json.dumps(c)[1:-1] not in text
        assert json.dumps(c, ensure_ascii=False)[1:-1] not in text
    assert chain.token not in text
    events = checks.declared_from(checks.load_events(raw), SERVICE)
    kinds = [e["kind"] for e in events]
    assert kinds.count("llm.request") == chain.calls
    assert kinds.count("mcp.call") == chain.tools
    assert all(e["data"].get("body_sha256") for e in events if e["kind"] == "llm.request")


# --- Failure isolation ----------------------------------------------------------


def test_gateway_down_never_slows_or_breaks_the_collector(tmp_path: Path) -> None:
    dead = f"http://127.0.0.1:{harness.free_port()}"
    col = harness.Collector(f"bin:{OTELCOL}", tmp_path, "down", dead, "placeholder")
    col.start()
    try:
        body, _, _ = request(["DOWN-MARK"])
        times = []
        for _ in range(30):
            req = urllib.request.Request(
                col.otlp_url,
                data=json.dumps(body).encode(),
                headers={"content-type": "application/json"},
            )
            started = time.monotonic()
            with urllib.request.urlopen(req, timeout=10) as resp:
                assert resp.status == 200
            times.append(time.monotonic() - started)
        assert max(times) < 1.0, times
        deadline = time.monotonic() + 15
        spans: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            if col.backend.exists():
                spans = checks.otlp_json_spans(checks.complete_lines(col.backend.read_text()))
            if len(spans) >= 90:
                break
            time.sleep(0.5)
        assert len(spans) == 90, "the team's backend gets every span while Undenia is down"
    finally:
        col.stop()
    assert col.proc is None


def test_a_full_undenia_queue_never_reaches_the_app(tmp_path: Path) -> None:
    """The batch processor decouples the receiver from the Undenia exporter's queue."""
    small = tmp_path / "small-queue.yaml"
    small.write_text(
        "exporters:\n  otlphttp/undenia:\n    sending_queue:\n      queue_size: 2\n"
        "      num_consumers: 1\n"
        "processors:\n  batch/undenia:\n    timeout: 10ms\n    send_batch_size: 1\n"
    )
    dead = f"http://127.0.0.1:{harness.free_port()}"
    col = harness.Collector(
        f"bin:{OTELCOL}", tmp_path, "full", dead, "placeholder", ("undenia.yaml", str(small))
    )
    col.start()
    try:
        body, _, _ = request(["FULL-MARK"])
        for _ in range(20):
            req = urllib.request.Request(
                col.otlp_url,
                data=json.dumps(body).encode(),
                headers={"content-type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                assert resp.status == 200
        time.sleep(2)
    finally:
        col.stop()
    assert "Rejecting data" in col.log.read_text(), "the queue did fill up"
    spans = checks.otlp_json_spans(checks.complete_lines(col.backend.read_text()))
    assert len(spans) == 60
