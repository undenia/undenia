# SPDX-License-Identifier: Apache-2.0
"""End-to-end check: Pydantic AI → undenia-gateway → verified export.

Starts, on loopback only:

    fake OpenAI provider ◀── undenia-gateway (/openai) ◀── Pydantic AI app (model calls)
                                   ▲
                                   └── POST /v1/otlp/traces ◀── the app's spans (OTLP/HTTP)

``app.py`` runs the five cases (tool call, streamed call, failed model call,
failed tool call, fallback model) twice: with the standard OpenTelemetry SDK
only, and with the ``undenia-pydantic-ai`` helper. A short batch delay and
slow tools export the calls before their run span, as in long runs. The two
examples of ``examples/`` run too. The app must keep working when the
gateway refuses its token or is down, without being held.

The gateway journal is then exported and checked with ``undenia-verify`` and
``undenia-verify-py``; the script asserts the declared events, their hashes,
the agent names, and that no prompt, answer, tool argument, result, key or
token leaked.

Usage (from integrations/pydantic-ai, after ``cargo build -p undenia-gateway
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
from undenia.client import content_sha256

HERE = Path(__file__).resolve().parent
PROVIDER_KEY = "provider-key-TEST-" + os.urandom(6).hex()


def check(condition: bool, message: str) -> None:
    print(("ok   " if condition else "FAIL ") + message)
    if not condition:
        raise SystemExit(1)


def run(script: Path, env: dict[str, str], log: Path) -> tuple[int, float]:
    started = time.monotonic()
    with log.open("wb") as out:
        code = subprocess.run(
            [sys.executable, str(script)],
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
            timeout=180,
            check=False,
        ).returncode
    return code, time.monotonic() - started


def version() -> tuple[int, ...]:
    v = importlib.metadata.version("pydantic-ai-slim")
    otel = importlib.metadata.version("opentelemetry-sdk")
    print(f"     pydantic-ai-slim {v}, opentelemetry-sdk {otel}")
    return tuple(int(x) for x in v.split(".")[:2])


def documented(key: str, value: str) -> str:
    return content_sha256({"attributes": {key: value}, "events": []})


ARGS_HASHES = {
    documented(key, json.dumps(fake_provider.TOOL_ARGS, separators=sep))
    for key in ("gen_ai.tool.call.arguments", "tool_arguments")
    for sep in ((",", ":"), (", ", ": "))
}
RESULT_HASHES = {
    documented(key, app.TOOL_RESULT) for key in ("gen_ai.tool.call.result", "tool_response")
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    pyd = version()

    provider_port = harness.free_port()
    fake_provider.start(provider_port, PROVIDER_KEY)
    gw = harness.Gateway(args.bin_dir.resolve(), provider_port, PROVIDER_KEY)
    print(f"work directory: {gw.work}")
    token = gw.token("invoice-app")

    def env(service: str, setup: str, endpoint: str, bearer: str) -> dict[str, str]:
        e = {
            **os.environ,
            "APP_SETUP": setup,
            "APP_SERVICE": service,
            "APP_TOOL_DELAY": "0.3",
            "OTEL_BSP_SCHEDULE_DELAY": "50",
            "OPENAI_BASE_URL": f"{gw.url}/openai/v1",
            "OPENAI_API_KEY": token,
            "OTEL_SERVICE_NAME": service,
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"{endpoint}/v1/otlp/traces",
            "OTEL_EXPORTER_OTLP_TRACES_HEADERS": f"Authorization=Bearer%20{bearer}",
            "OTEL_EXPORTER_OTLP_TRACES_COMPRESSION": "gzip",
            "OTEL_LOGS_EXPORTER": "none",
            "OTEL_METRICS_EXPORTER": "none",
            "UNDENIA_ENDPOINT": endpoint,
            "UNDENIA_TOKEN": bearer,
        }
        e.pop("OTEL_TRACES_SAMPLER", None)
        return e

    app_py = HERE / "app.py"
    examples = HERE.parent / "examples"
    dead = f"http://127.0.0.1:{harness.free_port()}"
    with gw:
        for setup in ("plain", "helper"):
            code, secs = run(
                app_py, env(f"pyd-{setup}", setup, gw.url, token), gw.work / f"{setup}.log"
            )
            print(f"     app ({setup}) ran in {secs:.1f} s")
            check(code == 0, f"app ({setup} setup) runs through the gateway")
        code, _ = run(
            examples / "plain_otel.py",
            env("example-plain", "plain", gw.url, token),
            gw.work / "ex1.log",
        )
        check(code == 0, "examples/plain_otel.py runs")
        code, _ = run(
            examples / "with_helper.py", env("unused", "helper", gw.url, token), gw.work / "ex2.log"
        )
        check(code == 0, "examples/with_helper.py runs")
        for setup in ("plain", "helper"):
            code, _ = run(
                app_py,
                env(f"pyd-badtoken-{setup}", setup, gw.url, "not-a-token"),
                gw.work / "bad.log",
            )
            check(code == 0, f"app ({setup}) still works when the gateway refuses its token")
            code, secs = run(
                app_py, env(f"pyd-down-{setup}", setup, dead, token), gw.work / "down.log"
            )
            print(f"     app ({setup}) with the receiver down: {secs:.1f} s")
            check(code == 0, f"app ({setup}) still works when the receiver is down")
            check(secs < 30, f"app ({setup}) is not held by an unreachable receiver")

    export = gw.export()
    rust, py, output = gw.verify(export)
    print(output.strip())
    check(rust, "undenia-verify: intact")
    check(py, "undenia-verify-py: intact")

    raw = export.read_bytes()
    must_not_leak = {
        "prompt": app.PROMPT_TEXT,
        "streamed prompt": app.STREAM_PROMPT,
        "charge prompt": app.CHARGE_PROMPT,
        "fallback prompt": app.FALLBACK_PROMPT,
        "instructions": app.SYSTEM_TEXT,
        "answer": fake_provider.ANSWER_TEXT,
        "tool arguments": fake_provider.TOOL_ARGS["note"],
        "tool result": app.TOOL_RESULT,
        "tool error message": app.TOOL_ERROR,
        "example prompt": "EXAMPLE-PROMPT",
        "example result": "EXAMPLE-RESULT",
        "name from the prompt": "alice",
        "provider key": PROVIDER_KEY,
        "gateway token": token,
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    evts = harness.events(export)
    for setup in ("plain", "helper"):
        service = f"pyd-{setup}"
        mine = harness.declared(evts, service)
        kinds = [e["kind"] for e in mine]
        # 2.x also records the fallback's failed attempt as a model call.
        n_calls = 7 if pyd >= (2,) else 6
        check(
            kinds.count("llm.request") == n_calls and kinds.count("llm.response") == n_calls,
            f"{service}: {n_calls} model calls declared",
        )
        check(
            kinds.count("mcp.call") == 2 and kinds.count("mcp.result") == 2,
            f"{service}: 2 tool calls declared",
        )
        check(
            all(e["agent"]["id"] == "invoice-app" for e in mine),
            f"{service}: attributed to the token",
        )
        check(
            all(e["data"]["via"].get("version") == "1.0.0" for e in mine), f"{service}: via version"
        )
        calls = {e["data"]["tool"]: e["data"] for e in mine if e["kind"] == "mcp.call"}
        results = {e["data"]["tool"]: e["data"] for e in mine if e["kind"] == "mcp.result"}
        check(set(calls) == {"lookup_invoice", "charge_card"}, f"{service}: tool names")
        check(
            all(c["args_sha256"] in ARGS_HASHES for c in calls.values()),
            f"{service}: args_sha256 is the documented hash of the arguments",
        )
        check(
            results["lookup_invoice"]["result_sha256"] in RESULT_HASHES,
            f"{service}: result_sha256 is the documented hash of the result",
        )
        check(
            results["charge_card"].get("error") == "RuntimeError"
            and results["charge_card"].get("result_missing") is True,
            f"{service}: the failed tool call carries its error type, no result",
        )
        check(
            all(c["call_id"] == fake_provider.CALL_ID for c in calls.values()),
            f"{service}: tool call ids",
        )
        responses = [e["data"] for e in mine if e["kind"] == "llm.response"]
        check(
            sum(1 for r in responses if r.get("error")) == (2 if pyd >= (2,) else 1),
            f"{service}: the failed model call (and 2.x fallback attempt) carries an error",
        )
        check(
            all("body_missing" not in r for r in responses if not r.get("error")),
            f"{service}: answers are hashed",
        )
        names = {e["data"].get("declared_agent_id") for e in mine}
        if setup == "helper" or pyd >= (1, 74):
            expected = {app.AGENT_NAME}
            if setup == "plain" and pyd >= (2,):
                # The failed attempt span of the fallback does not name the agent.
                names.discard(service)
            check(names == expected, f"{service}: every call names {app.AGENT_NAME} ({names})")
        else:
            print(f"note {service}: Pydantic AI < 1.74 without the helper: agents {names}")
        backup = [r for r in responses if r["model"] == "gpt-backup"]
        check(
            len(backup) == 1 and not backup[0].get("error") and "body_missing" not in backup[0],
            f"{service}: the fallback's answering call is recorded with its hashes",
        )

    for service in ("example-plain", "invoice-app"):
        kinds = [e["kind"] for e in harness.declared(evts, service)]
        check(
            kinds.count("llm.request") == 2 and kinds.count("mcp.call") == 1,
            f"{service}: the example's 2 model calls and 1 tool call are declared",
        )
    check(
        not any(
            harness.declared(evts, s)
            for s in (
                "pyd-badtoken-plain",
                "pyd-badtoken-helper",
                "pyd-down-plain",
                "pyd-down-helper",
            )
        ),
        "nothing recorded from the refused and unreachable runs",
    )
    observed = [
        e for e in evts if e["kind"] == "llm.request" and e["data"].get("source") != "declared"
    ]
    check(
        len(observed) >= 14, f"the gateway also recorded the {len(observed)} model calls it proxied"
    )

    if not args.keep:
        gw.cleanup()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
