# SPDX-License-Identifier: Apache-2.0
"""End-to-end check: VoltAgent → undenia-gateway → verified export.

Starts, on loopback only:

    fake OpenAI provider ◀── undenia-gateway (/openai) ◀── app (model calls)
                                   ▲
                                   └── POST /v1/otlp/traces ◀── AI SDK spans (OTLP/HTTP)

Runs, with the documented setup (``typescript/examples/undenia.ts``) and no
Undenia package:

* ``typescript/app.ts`` (tool call, streamed call, failed model call, failed
  tool call, structured answer, sub-agent);
* ``typescript/examples/invoice-agent.ts``;
* the app again with a refused token and with the gateway down: it must
  keep working, without being held.

The gateway journal is then exported and checked with ``undenia-verify`` and
``undenia-verify-py``; the script asserts the declared events, the agent
identity, the model-call hashes, and that no prompt, answer, tool argument,
result, key or token leaked.

Usage (from integrations/voltagent, after ``cargo build -p undenia-gateway
-p undenia-verify`` at the repository root)::

    uv sync --locked && (cd typescript && pnpm install --frozen-lockfile)
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_provider
import harness

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TS = ROOT / "typescript"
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
    for name in ("@voltagent/core", "ai", "@opentelemetry/sdk-trace-base"):
        meta = json.loads((TS / "node_modules" / name / "package.json").read_text())
        print(f"     {name} {meta['version']}")

    provider_port = harness.free_port()
    fake_provider.start(provider_port, PROVIDER_KEY)
    gw = harness.Gateway(args.bin_dir.resolve(), provider_port, PROVIDER_KEY)
    print(f"work directory: {gw.work}")
    token = gw.token("invoice-app")
    dead = f"http://127.0.0.1:{harness.free_port()}"

    def env(service: str, endpoint: str, bearer: str) -> dict[str, str]:
        return harness.node_env(
            # Model calls through the gateway's LLM proxy, with the gateway token.
            OPENAI_BASE_URL=f"{gw.url}/openai/v1",
            OPENAI_API_KEY=token,
            MODEL_ID="gpt-e2e",
            OTEL_SERVICE_NAME=service,
            OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=f"{endpoint}/v1/otlp/traces",
            OTEL_EXPORTER_OTLP_TRACES_HEADERS=f"Authorization=Bearer%20{bearer}",
            OTEL_EXPORTER_OTLP_TRACES_COMPRESSION="gzip",
            OTEL_EXPORTER_OTLP_TRACES_TIMEOUT="5000",
        )

    node_app = ["node", str(TS / "app.ts")]
    with gw:
        code, secs = run(node_app, env("voltagent-app", gw.url, token), gw.work / "app.log")
        print(f"     app ran in {secs:.1f} s")
        check(code == 0, "app runs through the gateway")
        code, _ = run(
            ["node", str(TS / "examples" / "invoice-agent.ts")],
            env("voltagent-example", gw.url, token),
            gw.work / "example.log",
        )
        check(code == 0, "typescript/examples/invoice-agent.ts runs")
        code, _ = run(
            node_app, env("voltagent-badtoken", gw.url, "not-a-token"), gw.work / "bad.log"
        )
        check(code == 0, "app still works when the gateway refuses its token")
        code, secs = run(node_app, env("voltagent-down", dead, token), gw.work / "down.log")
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
        "canary prefix": "CANARY-",
        "name from the prompt": "alice",
        "provider key": PROVIDER_KEY,
        "gateway token": token,
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")
        check(json.dumps(value).encode() not in raw, f"export does not contain the {label} (JSON)")

    evts = harness.events(export)
    mine = harness.declared(evts, "voltagent-app")
    kinds = [e["kind"] for e in mine]
    check(
        kinds.count("llm.request") == 12 and kinds.count("llm.response") == 12,
        "app: 12 model calls declared",
    )
    check(
        kinds.count("mcp.call") == 5 and kinds.count("mcp.result") == 5,
        "app: 5 tool calls declared",
    )
    check(all(e["agent"]["id"] == "invoice-app" for e in mine), "app: attributed to the token")
    check(
        {e["data"].get("declared_agent_id") for e in mine}
        == {"invoice_agent", "desk_agent", "clerk_agent"},
        "app: every event names its agent, the sub-agent included",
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
    check(all(c["server"] == "voltagent-app:local" for c in calls), "app: server <service>:local")
    check(
        not any("args_missing" in c for c in calls), "app: the arguments of every tool are hashed"
    )
    kinds = [e["kind"] for e in harness.declared(evts, "voltagent-example")]
    check(
        kinds.count("llm.request") == 2 and kinds.count("mcp.call") == 1,
        "example: 2 model calls and 1 tool call declared",
    )
    check(
        not any(harness.declared(evts, s) for s in ("voltagent-badtoken", "voltagent-down")),
        "nothing recorded from the refused and unreachable runs",
    )
    observed = [
        e for e in evts if e["kind"] == "llm.request" and e["data"].get("source") != "declared"
    ]
    check(
        len(observed) >= 12 + 2,
        f"the gateway also recorded the {len(observed)} model calls it proxied",
    )

    if not args.keep:
        gw.cleanup()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
