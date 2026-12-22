# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the OpenTelemetry Collector setup (#61).

Starts, on loopback only::

    app.py ──OTLP/HTTP──▶ otelcol-contrib ──▶ file exporter ("your tracing backend")
    (OpenAI SDK,           │  your config + config/undenia.yaml
     openai-v2             └─ traces/undenia: filter → batch → otlphttp
     instrumentation)                  │
         │                             ▼
         └──▶ fake OpenAI provider   undenia-gateway  POST /v1/otlp/traces

Scenarios, each with its own ``service.name``:

1. ``invoice-app``: the documented setup (span filter). Model and tool
   calls are recorded, non-GenAI spans never reach the gateway, the team's
   backend still gets every span.
2. ``invoice-app-traces``: with ``config/undenia-whole-traces.yaml``: the
   call below a non-GenAI ``plan`` span is attributed to the agent too.
3. ``invoice-app-outage``: the gateway is down while the app runs. The app
   is not slowed, the backend gets everything, and the Collector delivers
   the spans once the gateway is back (retry queue).
4. ``invoice-app-badtoken``: the gateway refuses the Collector's token. The
   app and the backend are unaffected; nothing is recorded.

Then the gateway journal is exported and checked with ``undenia-verify`` and
``undenia-verify-py``; no prompt, answer, tool argument or result, user
email, database query, provider key or token appears in it, nor in the
Collector's logs.

Usage (from integrations/otel-collector, after
``cargo build -p undenia-gateway -p undenia-verify``)::

    uv sync --locked
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug \\
        --collector bin:/path/to/otelcol-contrib
    # or the official image:
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug \\
        --collector docker:otel/opentelemetry-collector-contrib:0.167.0

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
# The fake OpenAI provider of the OTLP receiver's end-to-end check.
sys.path.insert(1, str(Path(__file__).resolve().parents[2] / "otel" / "e2e"))

import fake_provider

import app
import checks
import harness

HERE = Path(__file__).resolve().parent
PROVIDER_KEY = "provider-key-TEST-" + os.urandom(6).hex()
FAILED: list[str] = []


def check(condition: bool, message: str) -> None:
    print(("ok   " if condition else "FAIL ") + message, flush=True)
    if not condition:
        FAILED.append(message)


def run_app(service: str, collector: harness.Collector, provider_port: int) -> tuple[int, float]:
    env = {
        **os.environ,
        "E2E_SERVICE": service,
        "OPENAI_BASE_URL": f"http://127.0.0.1:{provider_port}/v1",
        "OPENAI_API_KEY": PROVIDER_KEY,
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": collector.otlp_url,
        "OTEL_EXPORTER_OTLP_TRACES_COMPRESSION": "gzip",
        "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "span_only",
        "OTEL_SEMCONV_STABILITY_OPT_IN": "gen_ai_latest_experimental",
        "OTEL_LOGS_EXPORTER": "none",
        "OTEL_METRICS_EXPORTER": "none",
    }
    started = time.monotonic()
    with (collector.work / f"app-{service}.log").open("wb") as out:
        code = subprocess.run(
            [sys.executable, str(HERE / "app.py")],
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
            timeout=120,
            check=False,
        ).returncode
    return code, time.monotonic() - started


def backend_spans(collector: harness.Collector, service: str) -> Counter[str]:
    if not collector.backend.exists():
        return Counter()
    spans = checks.otlp_json_spans(checks.complete_lines(collector.backend.read_text()))
    return Counter(s["name"] for s in spans if s["service"] == service)


def wait_backend(collector: harness.Collector, service: str, timeout: float = 20) -> Counter[str]:
    deadline = time.monotonic() + timeout
    while True:
        names = backend_spans(collector, service)
        if sum(names.values()) >= app.ALL_SPANS or time.monotonic() > deadline:
            return names
        time.sleep(0.5)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument(
        "--collector",
        required=True,
        help="bin:<path to otelcol-contrib> or docker:<official image reference>",
    )
    parser.add_argument(
        "--fixtures", type=Path, help="save the requests the Collector forwards in this folder"
    )
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    work = Path(tempfile.mkdtemp(prefix="undenia-otelcol-e2e-"))
    print(f"work directory: {work}")

    if args.collector.startswith("bin:"):
        version = subprocess.run(
            [args.collector[4:], "--version"], capture_output=True, text=True, check=True
        ).stdout.strip()
        print(f"     {version}")
    else:
        print(f"     image {args.collector[7:]}")

    provider_port = harness.free_port()
    fake_provider.start(provider_port, PROVIDER_KEY)
    gw = harness.Gateway(args.bin_dir, work, provider_port, PROVIDER_KEY)
    gw.setup()
    token = gw.token()
    gw.start()

    def collector(name: str, *overlays: str, bearer: str = token) -> harness.Collector:
        return harness.Collector(
            args.collector,
            work,
            name,
            gw.url,
            bearer,
            overlays=overlays or ("undenia.yaml",),
        )

    # 0. What the Collector forwards (captured, also saved as test fixtures).
    server, bodies = harness.capture_server()
    col = harness.Collector(
        args.collector, work, "capture", f"http://127.0.0.1:{server.server_port}", token
    )
    col.start()
    code, _ = run_app("invoice-app-capture", col, provider_port)
    wait_backend(col, "invoice-app-capture")
    time.sleep(6)  # batch/undenia timeout (5 s)
    col.stop()
    server.shutdown()
    check(code == 0 and bool(bodies), "the Collector forwards the app's spans")
    check(
        all(auth == f"Bearer {token}" for auth, _ in bodies),
        "every forwarded request carries the token in the Authorization header",
    )
    forwarded = [s for _, body in bodies for s in checks.otlp_spans(body)]
    problems = checks.check_forwarded(
        forwarded,
        "invoice-app-capture",
        "2.3.0",
        detect_keys=checks.receiver_detect_keys(checks.TABLES_RS.read_text()),
        dropped_names=app.NON_GENAI_SPANS,
        dropped_marks=app.NON_GENAI_MARKS,
    )
    for p in problems:
        print(f"     {p}")
    check(not problems, "only GenAI spans are forwarded, with resource, scope and events intact")
    if args.fixtures:
        args.fixtures.mkdir(parents=True, exist_ok=True)
        for old in args.fixtures.glob("*.pb"):
            old.unlink()
        for i, (_, body) in enumerate(bodies):
            (args.fixtures / f"forwarded-{i:02d}.pb").write_bytes(body)
        print(f"     {len(bodies)} forwarded request(s) saved in {args.fixtures}")

    # 1. The documented setup.
    col = collector("filter")
    col.start()
    code, _ = run_app("invoice-app", col, provider_port)
    check(code == 0, "app runs with the Collector in front of the gateway")
    names = wait_backend(col, "invoice-app")
    col.stop()
    check(sum(names.values()) == app.ALL_SPANS, f"the team's backend got all {app.ALL_SPANS} spans")
    check(all(names[n] == 1 for n in app.NON_GENAI_SPANS), "including the non-GenAI spans")

    # 2. Whole traces.
    col = collector("traces", "undenia.yaml", "undenia-whole-traces.yaml")
    col.start()
    code, _ = run_app("invoice-app-traces", col, provider_port)
    check(code == 0, "app runs with the whole-traces overlay")
    names = wait_backend(col, "invoice-app-traces")
    time.sleep(11)  # decision_wait (10 s)
    col.stop()
    check(sum(names.values()) == app.ALL_SPANS, "the backend got every span (whole traces)")

    # 3. Gateway down while the app runs, back later.
    gw.stop()
    col = collector("outage")
    col.start()
    code, secs = run_app("invoice-app-outage", col, provider_port)
    print(f"     app run with the gateway down: {secs:.1f} s")
    check(code == 0, "app still works when the gateway is down")
    check(secs < 20, "app is not held by the gateway outage")
    names = wait_backend(col, "invoice-app-outage")
    check(sum(names.values()) == app.ALL_SPANS, "the backend got every span during the outage")
    time.sleep(8)  # a few failed export attempts
    gw.start()
    time.sleep(40)  # retry_on_failure: max_interval 30 s
    col.stop()

    # 4. Token refused.
    col = collector("badtoken", bearer="ugw1.not-a-valid-token")
    col.start()
    code, secs = run_app("invoice-app-badtoken", col, provider_port)
    check(code == 0 and secs < 20, "app unaffected when the gateway refuses the token")
    names = wait_backend(col, "invoice-app-badtoken")
    time.sleep(6)
    col.stop()
    check(sum(names.values()) == app.ALL_SPANS, "the backend got every span (token refused)")
    gw.stop()

    export = work / "export.jsonl"
    raw = gw.export()
    export.write_bytes(raw)
    rust_ok, py_ok, out = gw.verify(export)
    print(out.strip())
    check(rust_ok, "undenia-verify: intact")
    check(py_ok, "undenia-verify-py: intact")

    secrets = {
        "prompt": app.PROMPT_TEXT,
        "streamed prompt": app.STREAM_PROMPT,
        "plan prompt": app.PLAN_PROMPT,
        "embedded text": app.EMBED_TEXT,
        "answer": fake_provider.ANSWER_TEXT,
        "tool arguments": "ARGS-MARK-7105",
        "tool result": "RESULT-MARK-7106",
        "tool error message": "TOOL-ERROR-MARK-7107",
        "user email": "USER-MARK-7108",
        "database query": "DB-MARK-7109",
        "provider key": PROVIDER_KEY,
        "gateway token": token,
    }
    found = checks.leaks(raw, secrets)
    check(not found, f"export contains nothing in clear {found or ''}")
    logs = b"".join(p.read_bytes() for p in work.glob("collector-*.log"))
    logs += b"".join(p.read_bytes() for p in work.glob("gateway-*.log"))
    found = checks.leaks(logs, {"gateway token": token, "provider key": PROVIDER_KEY})
    check(not found, f"Collector and gateway logs do not contain the token {found or ''}")
    check(b"invoke_agent" not in raw and b"GET /invoices" not in raw, "span names are not copied")

    events = checks.load_events(raw)
    common = {
        "token_agent": harness.TOKEN_AGENT,
        "declared_agent": app.AGENT_ID,
        "tool_args": app.TOOL_ARGS,
        "tool_result": app.TOOL_RESULT,
        "tool_error": app.TOOL_ERROR,
    }
    for service, plan_agent in (
        ("invoice-app", "invoice-app"),
        ("invoice-app-traces", app.AGENT_ID),
        ("invoice-app-outage", "invoice-app-outage"),
    ):
        problems = checks.check_service(events, service, plan_agent=plan_agent, **common)
        for p in problems:
            print(f"     {p}")
        check(not problems, f"{service}: 5 model calls and 2 tool calls recorded as expected")
    check(
        not checks.declared_from(events, "invoice-app-badtoken"),
        "nothing recorded with a refused token",
    )
    if FAILED:
        print(f"{len(FAILED)} check(s) failed; work directory kept: {work}")
        return 1
    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
