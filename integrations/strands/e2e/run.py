# SPDX-License-Identifier: Apache-2.0
"""End-to-end check: Strands Agents → undenia-gateway → verified export.

Starts, on loopback only:

    fake OpenAI provider ◀── undenia-gateway (/openai) ◀── Strands app (model calls)
                                   ▲
                                   └── POST /v1/otlp/traces ◀── the app's spans (OTLP/HTTP)

Runs, with the documented setup and no Undenia package:

* ``app.py`` (Python; four cases: tool call, streamed call, failed model
  call, failed tool call), default and ``gen_ai_latest_experimental``
  conventions, OTLP/protobuf;
* ``examples/invoice_agent.py`` (Python example);
* ``typescript/app.ts`` and ``typescript/examples/invoice-agent.ts``
  (TypeScript, OTLP/JSON) when Node.js and ``typescript/node_modules`` are
  there (``--require-ts`` makes them mandatory);
* the Python app again with a refused token and with the gateway down: it
  must keep working, without being held.

The gateway journal is then exported and checked with ``undenia-verify`` and
``undenia-verify-py``; the script asserts the declared events, their hashes,
the agent identity, and that no prompt, answer, tool argument, result, key or
token leaked.

Usage (from integrations/strands, after ``cargo build -p undenia-gateway
-p undenia-verify`` at the repository root)::

    uv sync --locked
    (cd typescript && npm ci)          # optional: the TypeScript runs
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from undenia.client import content_sha256

import app
import fake_provider
import harness

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TS = ROOT / "typescript"
PROVIDER_KEY = "provider-key-TEST-" + os.urandom(6).hex()
TS_MARKS = (
    "CANARY-PROMPT-9801",
    "CANARY-STREAM-9802",
    "CANARY-CHARGE-9803",
    "CANARY-FAIL-9804",
    "CANARY-SYSTEM-9805",
    "CANARY-RESULT-9806",
    "CANARY-TOOLERROR-9807",
)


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


def documented(attrs: dict[str, str], events: list[dict[str, object]]) -> str:
    return content_sha256({"attributes": attrs, "events": events})


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--require-ts", action="store_true", help="fail without the TS runs")
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    for dist in ("strands-agents", "opentelemetry-sdk"):
        print(f"     {dist} {importlib.metadata.version(dist)}")
    strands = tuple(int(x) for x in importlib.metadata.version("strands-agents").split(".")[:2])

    provider_port = harness.free_port()
    fake_provider.start(provider_port, PROVIDER_KEY)
    gw = harness.Gateway(args.bin_dir.resolve(), provider_port, PROVIDER_KEY)
    print(f"work directory: {gw.work}")
    token = gw.token("invoice-app")
    dead = f"http://127.0.0.1:{harness.free_port()}"

    def env(service: str, endpoint: str, bearer: str, **extra: str) -> dict[str, str]:
        e = {
            **{k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "APP_"))},
            "OPENAI_BASE_URL": f"{gw.url}/openai/v1",
            "OPENAI_API_KEY": token,
            "OTEL_SERVICE_NAME": service,
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"{endpoint}/v1/otlp/traces",
            "OTEL_EXPORTER_OTLP_TRACES_HEADERS": f"Authorization=Bearer%20{bearer}",
            "OTEL_EXPORTER_OTLP_TRACES_COMPRESSION": "gzip",
            # Seconds for OpenTelemetry Python, milliseconds for JavaScript.
            "OTEL_EXPORTER_OTLP_TRACES_TIMEOUT": "5000" if service.startswith("ts") else "5",
            "UNDENIA_GATEWAY_URL": endpoint,
            "UNDENIA_TOKEN": bearer,
            "MODEL_ID": "gpt-e2e",
            **extra,
        }
        return e

    py_app = [sys.executable, str(HERE / "app.py")]
    node = shutil.which("node")
    with_ts = bool(node) and (TS / "node_modules").is_dir()
    if args.require_ts:
        check(with_ts, "Node.js and typescript/node_modules are there")
    with gw:
        code, secs = run(py_app, env("py-default", gw.url, token), gw.work / "py-default.log")
        print(f"     python app ran in {secs:.1f} s")
        check(code == 0, "python app runs through the gateway (default conventions)")
        latest = {"OTEL_SEMCONV_STABILITY_OPT_IN": "gen_ai_latest_experimental"}
        code, _ = run(py_app, env("py-latest", gw.url, token, **latest), gw.work / "py-latest.log")
        check(code == 0, "python app runs through the gateway (latest conventions)")
        code, _ = run(
            [sys.executable, str(ROOT / "examples" / "invoice_agent.py")],
            env("py-example", gw.url, token),
            gw.work / "py-example.log",
        )
        check(code == 0, "examples/invoice_agent.py runs")
        if with_ts and node:
            code, secs = run(
                [node, str(TS / "app.ts")], env("ts-default", gw.url, token), gw.work / "ts.log"
            )
            print(f"     typescript app ran in {secs:.1f} s")
            check(code == 0, "typescript app runs through the gateway (OTLP/JSON)")
            code, _ = run(
                [node, str(TS / "examples" / "invoice-agent.ts")],
                env("ts-example", gw.url, token),
                gw.work / "ts-example.log",
            )
            check(code == 0, "typescript/examples/invoice-agent.ts runs")
            code, _ = run(
                [node, str(TS / "app.ts")],
                env("ts-badtoken", gw.url, "not-a-token"),
                gw.work / "ts-bad.log",
            )
            check(code == 0, "typescript app still works when the gateway refuses its token")
            code, secs = run(
                [node, str(TS / "app.ts")], env("ts-down", dead, token), gw.work / "ts-down.log"
            )
            print(f"     typescript app with the receiver down: {secs:.1f} s")
            check(code == 0 and secs < 30, "typescript app still works when the receiver is down")
        else:
            print("note TypeScript runs skipped (no node or typescript/node_modules)")
        code, _ = run(py_app, env("py-badtoken", gw.url, "not-a-token"), gw.work / "bad.log")
        check(code == 0, "python app still works when the gateway refuses its token")
        code, secs = run(py_app, env("py-down", dead, token), gw.work / "down.log")
        print(f"     python app with the receiver down: {secs:.1f} s")
        check(code == 0, "python app still works when the receiver is down")
        check(secs < 30, "python app is not held by an unreachable receiver")

    export = gw.export()
    rust, py, output = gw.verify(export)
    print(output.strip())
    check(rust, "undenia-verify: intact")
    check(py, "undenia-verify-py: intact")

    raw = export.read_bytes()
    must_not_leak = {
        **{f"python mark {m[:20]}": m for m in app.MARKS},
        **{f"typescript mark {m}": m for m in TS_MARKS},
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
    services = ["py-default", "py-latest"] + (["ts-default"] if with_ts else [])
    for service in services:
        mine = harness.declared(evts, service)
        kinds = [e["kind"] for e in mine]
        check(
            kinds.count("llm.request") == 7 and kinds.count("llm.response") == 7,
            f"{service}: 7 model calls declared",
        )
        check(
            kinds.count("mcp.call") == 3 and kinds.count("mcp.result") == 3,
            f"{service}: 3 tool calls declared",
        )
        check(all(e["agent"]["id"] == "invoice-app" for e in mine), f"{service}: attributed")
        check(
            {e["data"].get("declared_agent_id") for e in mine} == {"invoice-agent-1"},
            f"{service}: every event claims invoice-agent-1",
        )
        calls = [e["data"] for e in mine if e["kind"] == "mcp.call"]
        results = [e["data"] for e in mine if e["kind"] == "mcp.result"]
        check(
            all(c["call_id"] == fake_provider.CALL_ID for c in calls), f"{service}: tool call ids"
        )
        check(
            all(c["server"] == f"{service}:local" for c in calls),
            f"{service}: server <service>:local",
        )
        responses = [e["data"] for e in mine if e["kind"] == "llm.response"]
        check(
            sum(1 for r in responses if r.get("error")) == 1,
            f"{service}: the failed model call carries an error",
        )
        check(
            all("body_missing" not in r for r in responses if not r.get("error")),
            f"{service}: answers are hashed",
        )
        failed = [r for r in results if r["tool"] == "charge_card"]
        check(
            len(failed) == 1 and failed[0].get("error") is not None,
            f"{service}: the failed tool call carries an error ({failed[0].get('error')})",
        )
        lookups = [r for r in results if r["tool"] == "lookup_invoice"]
        if service == "py-latest" and strands < (1, 51):
            print(f"note {service}: Strands < 1.51 latest conventions: tool content not hashed")
        else:
            check(
                all("result_missing" not in r and "args_missing" not in r for r in lookups),
                f"{service}: tool arguments and results are hashed",
            )
        if service == "py-default":
            # Strands' default conventions: the result is the `gen_ai.choice` event
            # of the tool span, `message` = the tool result's content blocks.
            body = json.dumps([{"text": app.TOOL_RESULT}])
            want = {
                documented({}, [{"name": "gen_ai.choice", "attributes": {"message": body, **x}}])
                for x in ({}, {"id": fake_provider.CALL_ID})
            }
            check(
                all(r["result_sha256"] in want for r in lookups),
                f"{service}: result_sha256 is the documented hash of the tool result",
            )
            message = {
                "role": "tool",
                "content": json.dumps(fake_provider.TOOL_ARGS),
                "id": fake_provider.CALL_ID,
            }
            args_hash = documented({}, [{"name": "gen_ai.tool.message", "attributes": message}])
            check(
                all(c["args_sha256"] == args_hash for c in calls),
                f"{service}: args_sha256 is the documented hash of the tool arguments",
            )

    for service in ["py-example"] + (["ts-example"] if with_ts else []):
        kinds = [e["kind"] for e in harness.declared(evts, service)]
        check(
            kinds.count("llm.request") == 2 and kinds.count("mcp.call") == 1,
            f"{service}: the example's 2 model calls and 1 tool call are declared",
        )
    check(
        not any(
            harness.declared(evts, s) for s in ("py-badtoken", "py-down", "ts-badtoken", "ts-down")
        ),
        "nothing recorded from the refused and unreachable runs",
    )
    observed = [
        e for e in evts if e["kind"] == "llm.request" and e["data"].get("source") != "declared"
    ]
    minimum = 7 * len(services) + 2
    check(
        len(observed) >= minimum,
        f"the gateway also recorded the {len(observed)} model calls it proxied",
    )

    if not args.keep:
        gw.cleanup()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
