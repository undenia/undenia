# SPDX-License-Identifier: Apache-2.0
"""End-to-end check: browser-use in a real browser → undenia-gateway → verified export.

Starts, on loopback only:

    fake provider and web page ◀── undenia-gateway (/openai) ◀── app (model calls)
                                         ▲
                                         └── POST /v1/otlp/traces ◀── Pydantic AI's spans

Runs, with the documented setup and no Undenia package, ``app.py`` (a page
read and judged, a failed tool, a refused model call), the example, then the
app with a refused token and with the receiver down: it must keep working.

The gateway journal is then exported and checked with ``undenia-verify`` and
``undenia-verify-py``; the script asserts the events, their attribution, and
that no task, page, answer, code, key or token leaked.

Usage (from integrations/browser-use, after ``cargo build -p undenia-gateway
-p undenia-verify`` at the repository root; Chrome or CHROME_PATH)::

    uv sync --locked && uv pip install browser-use==1.0.12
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
SERVICE = "browser-use-app"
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
    for dist in ("browser-use", "pydantic-ai-slim", "openai"):
        print(f"     {dist} {importlib.metadata.version(dist)}")
    print(f"     opentelemetry-sdk {importlib.metadata.version('opentelemetry-sdk')}")

    provider_port = harness.free_port()
    provider = fake_provider.start(provider_port, PROVIDER_KEY)
    gw = harness.Gateway(args.bin_dir.resolve(), provider_port, PROVIDER_KEY)
    print(f"work directory: {gw.work}")
    token = gw.token("invoice-app")
    dead = f"http://127.0.0.1:{harness.free_port()}"

    def env(service: str, endpoint: str, bearer: str) -> dict[str, str]:
        return {
            **{k: v for k, v in os.environ.items() if not k.startswith("OTEL_")},
            # Model calls through the gateway's LLM proxy, with the gateway token.
            "OPENAI_BASE_URL": f"{gw.url}/openai/v1",
            "OPENAI_API_KEY": token,
            "OTEL_SERVICE_NAME": service,
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"{endpoint}/v1/otlp/traces",
            "OTEL_EXPORTER_OTLP_TRACES_HEADERS": f"Authorization=Bearer%20{bearer}",
            "OTEL_EXPORTER_OTLP_TRACES_COMPRESSION": "gzip",
            "OTEL_EXPORTER_OTLP_TRACES_TIMEOUT": "5",
            "MODEL_ID": "gpt-e2e",
            "HOME": str(gw.work),
            "ANONYMIZED_TELEMETRY": "false",
            "BROWSER_USE_NO_UPDATE_CHECK": "1",
        }

    py_app = [sys.executable, str(HERE / "app.py")]
    with gw:
        code, secs = run(py_app, env(SERVICE, gw.url, token), gw.work / "app.log")
        print(f"     app ran in {secs:.1f} s")
        check(code == 0, "app runs through the gateway")
        lines = (gw.work / "app.log").read_text().splitlines()
        runs = [json.loads(line) for line in lines if line.startswith('{"seconds"')]
        check(
            [r["final"] for r in runs] == [fake_provider.FINAL, fake_provider.FINAL, None],
            "two runs answer, the refused one does not",
        )
        judged = runs[0]["judged"]
        print(f"     the first run was {'' if judged else 'not '}judged")
        seen = str([c["messages"] for c in provider.calls])
        check(fake_provider.PAGE in seen, "the agent read the page in the browser")
        check(app.TOOL_ERROR in seen, "the agent was told that charge_card failed")
        page = f"http://127.0.0.1:{provider_port}/invoice"
        code, _ = run(
            [sys.executable, str(ROOT / "examples" / "check_invoice.py"), page],
            env("browser-use-example", gw.url, token),
            gw.work / "example.log",
        )
        check(code == 0, "examples/check_invoice.py runs")
        code, _ = run(
            py_app, env("browser-use-badtoken", gw.url, "not-a-token"), gw.work / "bad.log"
        )
        check(code == 0, "app still works when the gateway refuses its token")
        code, secs = run(py_app, env("browser-use-down", dead, token), gw.work / "down.log")
        print(f"     app with the receiver down: {secs:.1f} s")
        check(code == 0, "app still works when the receiver is down")
        check(secs < 40, "app is not held by an unreachable receiver")

    export = gw.export()
    rust, py, output = gw.verify(export)
    print(output.strip())
    check(rust, "undenia-verify: intact")
    check(py, "undenia-verify-py: intact")

    raw = export.read_bytes()
    must_not_leak = {
        **{f"mark {m[:20]}": m for m in app.MARKS},
        "code of the agent": "wait_for_load",
        "canary prefix": "CANARY-",
        "name from the prompt": "alice",
        "provider key": PROVIDER_KEY,
        "gateway token": token,
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")
        check(json.dumps(value).encode() not in raw, f"export does not contain the {label} (JSON)")

    evts = harness.events(export)
    mine = harness.declared(evts, SERVICE)
    kinds = [e["kind"] for e in mine]
    by = [e["data"].get("declared_agent_id") for e in mine if e["kind"] == "llm.request"]
    check(by.count("agent") == 5, "app: the 5 model calls of the agent are declared")
    check(("judge" in by) == judged, "app: those of the judge too, under its own name")
    check(kinds.count("llm.response") == len(by), "app: with their answers")
    calls = [e["data"] for e in mine if e["kind"] == "mcp.call"]
    check(
        [c["tool"] for c in calls] == ["python", "finish", "charge_card", "finish"],
        "app: 4 tool calls declared",
    )
    check(kinds.count("mcp.result") == 4, "app: with their results")
    check(all(e["agent"]["id"] == "invoice-app" for e in mine), "app: attributed to the token")
    responses = [e["data"] for e in mine if e["kind"] == "llm.response"]
    check(sum(1 for r in responses if r.get("error")) == 1, "app: the refused call has an error")
    check(
        all("body_missing" not in r for r in responses if not r.get("error")),
        "app: answers are hashed",
    )
    check(all(c["server"] == f"{SERVICE}:local" for c in calls), "app: server <service>:local")
    check(not any("args_missing" in c for c in calls), "app: the code of every cell is hashed")
    kinds = [e["kind"] for e in harness.declared(evts, "browser-use-example")]
    check(
        kinds.count("llm.request") >= 2 and kinds.count("mcp.call") == 2,
        "example: its model calls and 2 tool calls declared",
    )
    check(
        not any(harness.declared(evts, s) for s in ("browser-use-badtoken", "browser-use-down")),
        "nothing recorded from the refused and unreachable runs",
    )
    observed = [
        e for e in evts if e["kind"] == "llm.request" and e["data"].get("source") != "declared"
    ]
    check(
        len(observed) >= 5 + 2,
        f"the gateway also recorded the {len(observed)} model calls it proxied",
    )

    if not args.keep:
        gw.cleanup()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
