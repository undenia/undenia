# SPDX-License-Identifier: Apache-2.0
"""End-to-end check: OpenLLMetry → undenia-gateway → verified export.

Starts, on loopback only:

    fake OpenAI provider ◀── undenia-gateway (/openai) ◀── app (model calls)
                                   ▲
                                   └── POST /v1/otlp/traces ◀── OpenLLMetry's spans (OTLP/HTTP)

Runs, with the documented setup (``Traceloop.init(exporter=
OTLPSpanExporter())`` and the standard ``OTEL_EXPORTER_OTLP_TRACES_*``
variables) and no Undenia package:

* ``app.py`` (four cases: tool call, streamed call, failed model call,
  failed tool call);
* ``examples/invoice_agent.py``;
* the app again with a refused token and with the gateway down: it must
  keep working, without being held.

The gateway journal is then exported and checked with ``undenia-verify`` and
``undenia-verify-py``; the script asserts the declared events, the agent
identity, the model-call hashes, and that no prompt, answer, tool argument,
result, key or token leaked.

Usage (from integrations/openllmetry, after ``cargo build -p undenia-gateway
-p undenia-verify`` at the repository root)::

    uv sync --locked
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import app
import fake_provider
import harness

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PROVIDER_KEY = "provider-key-TEST-" + os.urandom(6).hex()


def check(condition: bool, message: str) -> None:
    print(("ok   " if condition else "FAIL ") + message)
    if not condition:
        raise SystemExit(1)


def run(cmd: list[str], env: dict[str, str], log: Path) -> tuple[int, float]:
    started = time.monotonic()
    with log.open("wb") as out:
        code = subprocess.run(
            cmd, env=env, stdout=out, stderr=subprocess.STDOUT, timeout=180, check=False, cwd=ROOT
        ).returncode
    return code, time.monotonic() - started


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    for dist in ("traceloop-sdk", "opentelemetry-instrumentation-openai", "openai"):
        print(f"     {dist} {importlib.metadata.version(dist)}")
    print(f"     opentelemetry-sdk {importlib.metadata.version('opentelemetry-sdk')}")

    provider_port = harness.free_port()
    fake_provider.start(provider_port, PROVIDER_KEY)
    gw = harness.Gateway(args.bin_dir.resolve(), provider_port, PROVIDER_KEY)
    print(f"work directory: {gw.work}")
    token = gw.token("invoice-app")
    dead = f"http://127.0.0.1:{harness.free_port()}"

    def env(service: str, endpoint: str, bearer: str) -> dict[str, str]:
        return {
            **{k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "TRACELOOP_"))},
            # Model calls through the gateway's LLM proxy, with the gateway token.
            "OPENAI_BASE_URL": f"{gw.url}/openai/v1",
            "OPENAI_API_KEY": token,
            "OTEL_SERVICE_NAME": service,
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"{endpoint}/v1/otlp/traces",
            "OTEL_EXPORTER_OTLP_TRACES_HEADERS": f"Authorization=Bearer%20{bearer}",
            "OTEL_EXPORTER_OTLP_TRACES_COMPRESSION": "gzip",
            "OTEL_EXPORTER_OTLP_TRACES_TIMEOUT": "5",
            "MODEL_ID": "gpt-e2e",
        }

    py_app = [sys.executable, str(HERE / "app.py")]
    with gw:
        code, secs = run(py_app, env("oll-app", gw.url, token), gw.work / "app.log")
        print(f"     app ran in {secs:.1f} s")
        check(code == 0, "app runs through the gateway")
        code, _ = run(
            [sys.executable, str(ROOT / "examples" / "invoice_agent.py")],
            env("oll-example", gw.url, token),
            gw.work / "example.log",
        )
        check(code == 0, "examples/invoice_agent.py runs")
        code, _ = run(py_app, env("oll-badtoken", gw.url, "not-a-token"), gw.work / "bad.log")
        check(code == 0, "app still works when the gateway refuses its token")
        code, secs = run(py_app, env("oll-down", dead, token), gw.work / "down.log")
        print(f"     app with the receiver down: {secs:.1f} s")
        check(code == 0, "app still works when the receiver is down")
        check(secs < 30, "app is not held by an unreachable receiver")

    export = gw.export()
    rust, py, output = gw.verify(export)
    print(output.strip())
    check(rust, "undenia-verify: intact")
    check(py, "undenia-verify-py: intact")

    raw = export.read_bytes()
    must_not_leak = {
        **{f"mark {m[:20]}": m for m in app.MARKS},
        "answer": fake_provider.ANSWER_TEXT,
        "tool arguments": fake_provider.TOOL_ARGS["note"],
        "canary prefix": "CANARY-",
        "name from the prompt": "alice",
        "provider key": PROVIDER_KEY,
        "gateway token": token,
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")
        check(json.dumps(value).encode() not in raw, f"export does not contain the {label} (JSON)")

    evts = harness.events(export)
    mine = harness.declared(evts, "oll-app")
    kinds = [e["kind"] for e in mine]
    check(
        kinds.count("llm.request") == 7 and kinds.count("llm.response") == 7,
        "app: 7 model calls declared",
    )
    check(
        kinds.count("mcp.call") == 3 and kinds.count("mcp.result") == 3,
        "app: 3 tool calls declared",
    )
    check(all(e["agent"]["id"] == "invoice-app" for e in mine), "app: attributed to the token")
    check(
        {e["data"].get("declared_agent_id") for e in mine} == {"invoice_agent"},
        "app: every event claims invoice_agent (@agent)",
    )
    responses = [e["data"] for e in mine if e["kind"] == "llm.response"]
    check(sum(1 for r in responses if r.get("error")) == 1, "app: the failed model call has error")
    check(
        all("body_missing" not in r for r in responses if not r.get("error")),
        "app: answers are hashed",
    )
    results = [e["data"] for e in mine if e["kind"] == "mcp.result"]
    failed = [r for r in results if r.get("error")]
    check(
        [r["tool"] for r in failed] == ["charge_card"],
        f"app: the failed tool call carries an error ({failed[0].get('error') if failed else ''})",
    )
    calls = [e["data"] for e in mine if e["kind"] == "mcp.call"]
    check(all(c["server"] == "oll-app:local" for c in calls), "app: server <service>:local")
    # Gap 1 of design 0029: the receiver does not read traceloop.entity.*.
    print(
        "note tool arguments/results hashed: "
        f"{sum(1 for c in calls if 'args_missing' not in c)}/{len(calls)} "
        "(traceloop.entity.input/output, see design 0029)"
    )
    kinds = [e["kind"] for e in harness.declared(evts, "oll-example")]
    check(
        kinds.count("llm.request") == 2 and kinds.count("mcp.call") == 1,
        "example: 2 model calls and 1 tool call declared",
    )
    check(
        not any(harness.declared(evts, s) for s in ("oll-badtoken", "oll-down")),
        "nothing recorded from the refused and unreachable runs",
    )
    observed = [
        e for e in evts if e["kind"] == "llm.request" and e["data"].get("source") != "declared"
    ]
    check(
        len(observed) >= 7 + 2,
        f"the gateway also recorded the {len(observed)} model calls it proxied",
    )

    if not args.keep:
        gw.cleanup()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
