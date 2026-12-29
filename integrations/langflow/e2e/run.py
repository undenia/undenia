# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the Langflow setup (#73).

Starts, on loopback only::

    fake OpenAI provider ◀──┐
    fake MCP server ◀───────┼── undenia-gateway ◀── TLS ◀── Langflow (headless) ◀── API client
                            │      ▲  ▲                      │ │ │
                            │      │  └─ OTLP receiver ◀─────┘ │ │ Phoenix tracer (spans)
                            │      └──── MCP proxy ◀───────────┘ │ MCP Tools
                            └─────────── LLM proxy ◀─────────────┘ OpenAI provider

Langflow gets exactly the documented setup: the environment of
``examples/langflow.env`` (gateway URL, token, Phoenix tracer to the
receiver, batch export) and its MCP server registered by
``examples/configure.py``. The five cases of ``e2e/cases.py`` run through
Langflow's public API. Then a second Langflow runs the same cases with the
gateway's receiver unreachable and a refused token, to show flows are not
broken. At the end the gateway journal is exported and checked with both
verifiers, and the script asserts the observed and declared events and that
no prompt, answer, tool argument or result, token or key leaked.

Usage (from integrations/langflow, after ``cargo build -p undenia-gateway -p undenia-verify``)::

    uv sync --inexact
    uv pip install "langflow==<release>"
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import cases
import fake_mcp
import fake_provider
import harness
from langflow_server import Langflow

PROVIDER_KEY = "provider-key-TEST-0001"
SERVICE = "langflow-e2e"
FAILURES: list[str] = []


def check(condition: bool, message: str) -> None:
    print(("ok   " if condition else "FAIL ") + message)
    if not condition:
        FAILURES.append(message)


def configure_mcp(lf: Langflow, gateway: str, token: str) -> None:
    """``examples/configure.py --mcp records``, as a team runs it once."""
    out = subprocess.run(
        [
            sys.executable,
            str(HERE.parent / "examples" / "configure.py"),
            "--langflow",
            lf.url,
            "--gateway",
            gateway,
            "--mcp",
            "records",
        ],
        env={**os.environ, "LANGFLOW_API_KEY": lf.api_key, "UNDENIA_TOKEN": token},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    check(
        out.returncode == 0, f"configure.py registers the MCP server ({out.stderr.strip()[:200]})"
    )


def tls_env(cert: Path) -> dict[str, str]:
    """Langflow trusts the test certificate (httpx, requests and the OTLP exporter)."""
    return {
        "SSL_CERT_FILE": str(cert),
        "REQUESTS_CA_BUNDLE": str(cert),
        "LANGFLOW_SSRF_ALLOWED_HOSTS": "localhost",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--bin-dir", type=Path, default=harness.bin_dir())
    args = parser.parse_args()
    if args.bin_dir is None:
        parser.error("undenia-gateway / undenia-verify not found (--bin-dir)")

    provider = fake_provider.start(harness.free_port(), expected_key=PROVIDER_KEY)
    mcp_port = harness.free_port()
    mcp = subprocess.Popen(
        [sys.executable, str(HERE / "fake_mcp.py"), str(mcp_port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    fake_provider.wait_port(mcp_port)
    gw = harness.Gateway(
        args.bin_dir,
        provider_port=provider.server_address[1],
        provider_key=PROVIDER_KEY,
        mcp_port=mcp_port,
    )
    cert, key = harness.self_signed(gw.work)
    with gw:
        tls = harness.TlsTerminator(cert, key, gw.port)
        token = gw.token(SERVICE)

        # 1. The documented setup.
        env = {**cases.example_env(tls.url, token, SERVICE), **tls_env(cert)}
        lf = Langflow(env=env)
        started = time.monotonic()
        with lf:
            print(f"Langflow up in {time.monotonic() - started:.0f} s")
            configure_mcp(lf, tls.url, token)
            outcome = cases.run_cases(lf)
            time.sleep(7)  # the tracer's batch processor exports every 5 s
        print(f"answers: {sorted(outcome.answers)}; errors: {sorted(outcome.errors)}")
        check(
            set(outcome.answers) == {"model", "stream", "tool", "calculator", "tool_error"},
            "every case but the failed model call answers",
        )
        check(set(outcome.errors) == {"model_error"}, "the failed model call fails the run")
        check(
            all(a == fake_provider.ANSWER_TEXT for a in outcome.answers.values()),
            "answers are the provider's",
        )
        lf.cleanup()

        # 2. Receiver unreachable for the tracer, and a refused token: flows still run.
        broken = Langflow(
            env={
                **cases.example_env(tls.url, token, f"{SERVICE}-broken"),
                **tls_env(cert),
                "PHOENIX_COLLECTOR_ENDPOINT": f"https://localhost:{harness.free_port()}/v1/otlp/traces#",
            }
        )
        with broken:
            configure_mcp(broken, tls.url, token)
            down = cases.run_cases(broken)
        check(set(down.answers) == set(outcome.answers), "receiver down: flows answer as before")
        broken.cleanup()

    export = gw.export()
    rust, py, output = gw.verify(export)
    check(rust, "undenia-verify: intact")
    check(py, "undenia-verify-py: intact")
    if not (rust and py):
        print(output)
    evts = harness.events(export)
    report(evts, export.read_bytes(), token)
    mcp.terminate()
    provider.shutdown()
    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) failed; gateway work dir: {gw.work}")
        return 1
    gw.cleanup()
    print("\nall checks passed")
    return 0


def report(evts: list[dict[str, Any]], raw: bytes, token: str) -> None:
    observed = [
        e for e in evts if e["kind"].startswith(("llm.", "mcp.")) and "source" not in e["data"]
    ]
    declared = harness.declared(evts, via=SERVICE)
    kinds = Counter(e["kind"] for e in observed)
    print(f"observed: {dict(kinds)}")
    print(f"declared: {dict(Counter(e['kind'] for e in declared))}")

    # Observed by the proxies (signed by construction).
    models = Counter(e["data"].get("model") for e in observed if e["kind"] == "llm.request")
    check(models["gpt-4o-mini"] >= 8, f"LLM proxy records every model call ({models})")
    check(models["always-fails"] >= 1, "LLM proxy records the failed model call")
    failed = [
        e
        for e in observed
        if e["kind"] == "llm.response" and e["data"].get("model") == "always-fails"
    ]
    check(all(e["data"].get("status") == 400 for e in failed), "failed model call: status 400")
    tools = Counter(
        (e["data"]["server"], e["data"]["tool"], e["data"].get("status"))
        for e in observed
        if e["kind"] == "mcp.result"
    )
    check(
        tools[("records", "lookup_invoice", "ok")] >= 2,
        f"MCP proxy records the tool call ({tools})",
    )
    check(
        tools[("records", "void_invoice", "tool_error")] >= 2,
        "MCP proxy records the failed tool call",
    )
    agents = {e["agent"]["id"] for e in observed}
    check(agents == {SERVICE}, f"observed events are attributed to the token's agent ({agents})")

    # Declared by the Phoenix tracer through the receiver.
    calls = [e["data"] for e in declared if e["kind"] == "mcp.call"]
    results = [e["data"] for e in declared if e["kind"] == "mcp.result"]
    check(
        any(
            c["tool"] == "evaluate_expression" and c["server"] == f"{SERVICE}:local" for c in calls
        ),
        "receiver: the built-in calculator is an mcp.call (server <service>:local)",
    )
    check(
        any(c["tool"] == "lookup_invoice" for c in calls),
        "receiver: the MCP tool call is declared too",
    )
    check(
        any(r["tool"] == "void_invoice" and r.get("error") for r in results),
        "receiver: the failed tool call has an error",
    )
    requests = [e["data"] for e in declared if e["kind"] == "llm.request"]
    responses = [e["data"] for e in declared if e["kind"] == "llm.response"]
    check(
        any(r.get("model") == "gpt-4o-mini" for r in requests),
        "receiver: model calls with their model",
    )
    check(
        any(r.get("model") == "always-fails" and r.get("error") for r in responses),
        "receiver: the failed model call has an error",
    )
    check(all(e["agent"]["id"] == SERVICE for e in declared), "declared events: token's agent")
    check(
        not harness.declared(evts, via=f"{SERVICE}-broken"),
        "nothing recorded from the broken tracer",
    )

    # Nothing in clear.
    needles = [
        *cases.PROMPTS,
        "CANARY-",
        flows_system_prompt(),
        fake_provider.ANSWER_TEXT,
        fake_mcp.RESULT_TEXT,
        fake_mcp.ERROR_TEXT,
        fake_provider.TOOL_ARGS["invoice"],
        token,
        PROVIDER_KEY,
        "Traceback",
    ]
    leaked = [n for n in needles if n.encode() in raw]
    check(not leaked, f"no content, token or key in the export ({leaked})")


def flows_system_prompt() -> str:
    import flows

    return flows.SYSTEM_PROMPT


if __name__ == "__main__":
    raise SystemExit(main())
