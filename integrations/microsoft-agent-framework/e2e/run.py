# SPDX-License-Identifier: Apache-2.0
"""End-to-end check: Microsoft Agent Framework → undenia-gateway → verified export.

Starts, on loopback only:

    fake OpenAI provider ◀── undenia-gateway (/openai) ◀── Agent Framework app (model calls)
                                   ▲
                                   └── POST /v1/otlp/traces ◀── the app's spans (OTLP/HTTP)

``app.py`` runs the five cases (tool call, streamed run, failed model call,
failed tool call, Chat Completions client) three times: with Agent
Framework's own ``configure_otel_providers()`` and the standard variables,
with the OpenTelemetry SDK set up by hand, and with the
``undenia-agent-framework`` helper. A short batch delay and slow tools export
the calls before their agent span, as in long runs. The two examples of
``examples/`` run too. The app must keep working, without being held, when
the gateway refuses its token, when the token header is written in the form
Agent Framework does not decode (``Bearer%20``), and when the gateway is down.

The gateway journal is then exported and checked with ``undenia-verify`` and
``undenia-verify-py``; the script asserts the declared events, their hashes,
the agent identity, and that no prompt, instruction, answer, tool argument,
result, key or token leaked.

Usage (from integrations/microsoft-agent-framework, after ``cargo build -p
undenia-gateway -p undenia-verify`` at the repository root)::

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
SETUPS = ("plain", "manual", "helper")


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
            timeout=300,
            check=False,
        ).returncode
    return code, time.monotonic() - started


def version() -> tuple[int, ...]:
    v = importlib.metadata.version("agent-framework-core")
    otel = importlib.metadata.version("opentelemetry-sdk")
    print(f"     agent-framework-core {v}, opentelemetry-sdk {otel}")
    return tuple(int(x) for x in v.split(".")[:3])


def documented(key: str, value: str) -> str:
    return content_sha256({"attributes": {key: value}, "events": []})


ARGS_HASHES = {
    documented("gen_ai.tool.call.arguments", json.dumps(fake_provider.TOOL_ARGS, separators=sep))
    for sep in ((",", ":"), (", ", ": "))
}
RESULT = f"{app.TOOL_RESULT} ({len(fake_provider.TOOL_ARGS['query'])} chars asked)"
RESULT_HASH = documented("gen_ai.tool.call.result", RESULT)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    af = version()

    provider_port = harness.free_port()
    fake_provider.start(provider_port, PROVIDER_KEY)
    gw = harness.Gateway(args.bin_dir.resolve(), provider_port, PROVIDER_KEY)
    print(f"work directory: {gw.work}")
    token = gw.token("invoice-app")

    def env(service: str, setup: str, endpoint: str, bearer: str, sep: str = " ") -> dict[str, str]:
        e = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("OTEL_", "ENABLE_", "UNDENIA_", "OPENAI_"))
        }
        e.update(
            {
                "APP_SETUP": setup,
                "APP_SERVICE": service,
                "APP_TOOL_DELAY": "0.3",
                "OTEL_BSP_SCHEDULE_DELAY": "50",
                "OPENAI_BASE_URL": f"{gw.url}/openai/v1",
                "OPENAI_API_KEY": token,
                "OTEL_SERVICE_NAME": service,
                "OTEL_SERVICE_VERSION": "1.0.0",
                "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
                "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"{endpoint}/v1/otlp/traces",
                "OTEL_EXPORTER_OTLP_TRACES_HEADERS": f"Authorization=Bearer{sep}{bearer}",
                "ENABLE_SENSITIVE_DATA": "true",
                "UNDENIA_ENDPOINT": endpoint,
                "UNDENIA_TOKEN": bearer,
            }
        )
        return e

    app_py = HERE / "app.py"
    examples = HERE.parent / "examples"
    dead = f"http://127.0.0.1:{harness.free_port()}"
    with gw:
        for setup in SETUPS:
            code, secs = run(
                app_py, env(f"maf-{setup}", setup, gw.url, token), gw.work / f"{setup}.log"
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
        code, _ = run(
            app_py,
            env("maf-percent-plain", "plain", gw.url, token, sep="%20"),
            gw.work / "percent.log",
        )
        check(code == 0, "app (plain) still works with a 'Bearer%20' header it does not decode")
        for setup in SETUPS:
            code, _ = run(
                app_py,
                env(f"maf-badtoken-{setup}", setup, gw.url, "not-a-token"),
                gw.work / f"bad-{setup}.log",
            )
            check(code == 0, f"app ({setup}) still works when the gateway refuses its token")
            code, secs = run(
                app_py, env(f"maf-down-{setup}", setup, dead, token), gw.work / f"down-{setup}.log"
            )
            print(f"     app ({setup}) with the receiver down: {secs:.1f} s")
            check(code == 0, f"app ({setup}) still works when the receiver is down")
            check(secs < 60, f"app ({setup}) is not held by an unreachable receiver")

    export = gw.export()
    rust, py, output = gw.verify(export)
    print(output.strip())
    check(rust, "undenia-verify: intact")
    check(py, "undenia-verify-py: intact")

    raw = export.read_bytes()
    must_not_leak = {
        "prompt": app.PROMPT,
        "streamed prompt": app.STREAM_PROMPT,
        "charge prompt": app.CHARGE_PROMPT,
        "failing prompt": app.FAIL_PROMPT,
        "chat completions prompt": app.CC_PROMPT,
        "instructions": app.INSTRUCTIONS,
        "answer": fake_provider.ANSWER,
        "tool arguments": fake_provider.TOOL_ARGS["query"],
        "tool result": app.TOOL_RESULT,
        "tool error message": app.TOOL_ERROR,
        "canaries": "CANARY-",
        "example prompt": "EXAMPLE-PROMPT",
        "example result": "EXAMPLE-RESULT",
        "name from the prompt": "alice",
        "provider key": PROVIDER_KEY,
        "gateway token": token,
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    evts = harness.events(export)
    for setup in SETUPS:
        service = f"maf-{setup}"
        mine = harness.declared(evts, service)
        kinds = [e["kind"] for e in mine]
        check(
            kinds.count("llm.request") == 9 and kinds.count("llm.response") == 9,
            f"{service}: 9 model calls declared",
        )
        check(
            kinds.count("mcp.call") == 4 and kinds.count("mcp.result") == 4,
            f"{service}: 4 tool calls declared",
        )
        check(
            all(e["agent"]["id"] == "invoice-app" for e in mine),
            f"{service}: attributed to the token",
        )
        check(
            all(e["data"]["via"] == {"name": service, "version": "1.0.0"} for e in mine),
            f"{service}: via is the service name and version",
        )
        calls = [e["data"] for e in mine if e["kind"] == "mcp.call"]
        results = [e["data"] for e in mine if e["kind"] == "mcp.result"]
        check(
            all(c["args_sha256"] in ARGS_HASHES for c in calls),
            f"{service}: args_sha256 is the documented hash of the arguments",
        )
        check(
            all(c["call_id"].startswith("call_maf_") for c in calls),
            f"{service}: tool calls carry the model's tool call ids",
        )
        check(all(c["server"] == f"{service}:local" for c in calls), f"{service}: server is local")
        ok = [r for r in results if r["tool"] == "lookup_invoice"]
        check(
            len(ok) == 3 and all(r["result_sha256"] == RESULT_HASH for r in ok),
            f"{service}: result_sha256 is the documented hash of the result",
        )
        failed = [r for r in results if r["tool"] == "charge_card"]
        check(
            len(failed) == 1
            and failed[0].get("error") == "RuntimeError"
            and failed[0].get("result_missing") is True,
            f"{service}: the failed tool call carries its error type, no result",
        )
        responses = [e["data"] for e in mine if e["kind"] == "llm.response"]
        requests = [e["data"] for e in mine if e["kind"] == "llm.request"]
        check(
            [r.get("error") for r in responses if r.get("error")] == ["ChatClientException"],
            f"{service}: the failed model call carries its error",
        )
        check(
            all("body_missing" not in r for r in requests)
            and all("body_missing" not in r for r in responses if not r.get("error")),
            f"{service}: requests and answers are hashed",
        )
        names = {e["data"].get("declared_agent_id") for e in mine}
        if setup == "helper" and af >= (1, 2, 2):
            check(names == {app.AGENT_ID}, f"{service}: every call names {app.AGENT_ID}")
        elif setup == "helper":
            # Agent Framework < 1.2.2: the streamed run's 2 model calls and
            # 1 tool call have no parent; nothing links them to their agent.
            unnamed = [e for e in mine if e["data"].get("declared_agent_id") != app.AGENT_ID]
            check(
                names == {app.AGENT_ID, service} and len(unnamed) == 6,
                f"{service}: every call but the streamed run's names {app.AGENT_ID}",
            )
        else:
            # Calls exported before their agent span fall back to service.name.
            print(f"note {service}: without the helper, claimed agents {sorted(names)}")
            check(names <= {app.AGENT_ID, service}, f"{service}: claimed agents {names}")

    for service in ("example-plain", "invoice-app"):
        kinds = [e["kind"] for e in harness.declared(evts, service)]
        check(
            kinds.count("llm.request") == 2 and kinds.count("mcp.call") == 1,
            f"{service}: the example's 2 model calls and 1 tool call are declared",
        )
    refused = ["maf-percent-plain"] + [f"maf-{w}-{s}" for w in ("badtoken", "down") for s in SETUPS]
    check(
        not any(harness.declared(evts, s) for s in refused),
        "nothing recorded from the refused and unreachable runs",
    )
    observed = [
        e for e in evts if e["kind"] == "llm.request" and e["data"].get("source") != "declared"
    ]
    check(
        len(observed) >= 3 * 8 + 4,
        f"the gateway also recorded the {len(observed)} model calls it proxied",
    )
    if af < (1, 2, 2):
        print("note: Agent Framework < 1.2.2: streamed runs' calls are not linked to the agent")

    if not args.keep:
        gw.cleanup()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
