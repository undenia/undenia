# SPDX-License-Identifier: Apache-2.0
"""End-to-end check: Letta Code → undenia-gateway → fake provider and MCP server.

Runs the real Letta Code, headless, with agents kept on this machine, connected
to the gateway as the guide says, on loopback only:

* a new agent answers a prompt;
* the same agent calls an MCP tool, then one that fails;
* a model call the provider refuses;
* a refused gateway token, and a gateway that is down: nothing reaches the
  provider.

The gateway journal is then exported and checked with ``undenia-verify`` and
``undenia-verify-py``; the script asserts the calls recorded and that no
prompt, answer, argument, result, key or token leaked.

Usage (from integrations/letta, after ``cargo build -p undenia-gateway -p
undenia-verify`` at the repository root)::

    uv sync --locked
    export LETTA_BIN=$(e2e/install_letta.sh tested /tmp/letta-code | tail -n 1)
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_mcp
import fake_provider
import harness
import session

PROVIDER_KEY = "provider-key-TEST-" + os.urandom(6).hex()
PROMPT = "CANARY-PROMPT-8303"
CHAT = fake_provider.MODEL
FAIL = fake_provider.FAIL_MODEL


def check(condition: bool, message: str) -> None:
    print(("ok   " if condition else "FAIL ") + message, flush=True)
    if not condition:
        raise SystemExit(1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    command = session.letta()
    if command is None:
        raise SystemExit("letta not found (set LETTA_BIN)")
    version = subprocess.run([command, "--version"], check=True, capture_output=True, text=True)
    print(f"     letta {version.stdout.strip()}")

    port, mcp_port = harness.free_port(), harness.free_port()
    provider = fake_provider.start(port, PROVIDER_KEY)
    mcp = session.start_mcp(mcp_port)
    gw = harness.Gateway(args.bin_dir.resolve(), port, PROVIDER_KEY, mcp_port)
    print(f"work directory: {gw.work}")
    token = gw.token("letta-alice")

    try:
        with gw:
            letta = session.Letta(gw.work / "alice", gw.url, token)
            run = letta.connect()
            check(run.code == 0, "Letta Code connects to the gateway")
            run = letta.ask(f"hello {PROMPT}", CHAT, "--new-agent")
            check(run.code == 0, f"a new agent answers ({run.seconds:.1f} s)")
            check(fake_provider.ANSWER in run.output, "with the answer of the model")
            agent = letta.add_mcp()
            check(token not in letta.settings.read_text(), "the settings do not hold the token")
            for tool, result in (
                ("lookup_invoice", fake_mcp.RESULT_TEXT),
                ("void_invoice", fake_mcp.ERROR_TEXT),
            ):
                run = letta.ask(f"use {tool}_tool {PROMPT}", CHAT, "--agent", agent)
                check(run.code == 0, f"{tool}: the agent runs ({run.seconds:.1f} s)")
                seen = str(provider.calls[-1]["messages"][-1])
                check(result in seen, f"{tool}: the agent gets what the tool said")
            run = letta.ask("hello", FAIL, "--agent", agent)
            check(run.code != 0, "refused model call: the run fails")
            before = len(provider.calls)
            refused = session.Letta(gw.work / "refused", gw.url, "not-a-token")
            refused.connect()
            run = refused.ask("hello", CHAT, "--new-agent")
            check(run.code != 0, "refused token: the run fails")
            letta.connect_to(f"http://127.0.0.1:{harness.free_port()}")
            run = letta.ask("hello", CHAT, "--agent", agent)
            check(run.code != 0, f"gateway down: the run fails ({run.seconds:.1f} s)")
            check(len(provider.calls) == before, "neither reached the provider")
    finally:
        mcp.kill()

    export = gw.export()
    rust, py, output = gw.verify(export)
    print(output.strip())
    check(rust, "undenia-verify: intact")
    check(py, "undenia-verify-py: intact")

    evts = harness.events(export)
    # Letta Code also lists the models of the gateway (GET /v1/models).
    evts = [e for e in evts if e["data"].get("endpoint") != "/v1/models"]
    data = {
        kind: [e["data"] for e in evts if e["kind"] == kind]
        for kind in ("llm.request", "llm.response", "mcp.call", "mcp.result")
    }
    check(
        [d["model"] for d in data["llm.request"]] == [CHAT] * 5 + [FAIL],
        "6 model calls recorded",
    )
    check(
        [d["status"] for d in data["llm.response"]] == [200] * 5 + [400],
        "with their status",
    )
    check(
        all(d["tokens_in"] == 21 and d["tokens_out"] == 5 for d in data["llm.response"][:5]),
        "and their token counts",
    )
    check(
        [d["tool"] for d in data["mcp.call"]] == ["lookup_invoice", "void_invoice"],
        "2 tool calls recorded",
    )
    check(
        [d["status"] for d in data["mcp.result"]] == ["ok", "tool_error"],
        "with their outcome",
    )
    calls = [e for e in evts if e["kind"] in data]
    check(all(e["agent"]["id"] == "letta-alice" for e in calls), "attributed to the gateway token")
    check(
        all(e["data"].get("source") != "declared" for e in calls),
        "observed by the gateway, not declared",
    )

    raw = export.read_bytes()
    must_not_leak = {
        "canary prefix": "CANARY-",
        "tool result": fake_mcp.RESULT_TEXT,
        "provider key": PROVIDER_KEY,
        "gateway token": token,
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    if not args.keep:
        gw.cleanup()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
