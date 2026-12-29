# SPDX-License-Identifier: Apache-2.0
"""End-to-end check: Continue → undenia-gateway → fake provider and MCP server.

Runs Continue's real command line, headless, with the shipped
``config/config.yaml`` and the gateway token as its only key, on loopback:

* a prompt answered through an MCP tool, and one whose tool fails;
* a gpt-5 model, for which Continue uses the Responses API;
* a model call the provider refuses;
* a refused gateway token, and a gateway that is down: nothing reaches the
  provider.

The gateway journal is then exported and checked with ``undenia-verify`` and
``undenia-verify-py``; the script asserts the calls recorded and that no
prompt, answer, argument, result, key or token leaked.

Usage (from integrations/continue, after ``cargo build -p undenia-gateway -p
undenia-verify`` at the repository root)::

    uv sync --locked
    export CONTINUE_BIN=$(e2e/install_continue.sh tested /tmp/continue-cli | tail -n 1)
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
CHAT = fake_provider.MODEL
RESPONSES = fake_provider.RESPONSES_MODEL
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
    command = session.cn()
    if command is None:
        raise SystemExit("cn not found (set CONTINUE_BIN)")
    version = subprocess.run([command, "--version"], check=True, capture_output=True, text=True)
    print(f"     cn {version.stdout.strip()}")

    port, mcp_port = harness.free_port(), harness.free_port()
    provider = fake_provider.start(port, PROVIDER_KEY)
    mcp = session.start_mcp(mcp_port)
    gw = harness.Gateway(args.bin_dir.resolve(), port, PROVIDER_KEY, mcp_port)
    print(f"work directory: {gw.work}")
    token = gw.token("continue-alice")

    try:
        with gw:
            for name, prompt, model in (
                ("tool", "use lookup_invoice CANARY-PROMPT-8403", CHAT),
                ("failed tool", "use void_invoice CANARY-PROMPT-8403", CHAT),
                ("responses", "CANARY-PROMPT-8403 hello", RESPONSES),
            ):
                run = session.run(gw.work / name, gw.url, token, prompt, model)
                check(run.code == 0, f"{name}: cn runs ({run.seconds:.1f} s)")
                check(fake_provider.ANSWER in run.output, f"{name}: cn prints the answer")
                check(token not in run.files, f"{name}: cn writes the token in no file")
            run = session.run(gw.work / "refused", gw.url, token, "hello", FAIL)
            check(run.code != 0, "refused model call: cn fails")
            before = len(provider.calls)
            run = session.run(gw.work / "token", gw.url, "not-a-token", "hello")
            check(run.code != 0, "refused token: cn fails")
            dead = f"http://127.0.0.1:{harness.free_port()}"
            run = session.run(gw.work / "down", dead, token, "hello")
            check(run.code != 0, f"gateway down: cn fails ({run.seconds:.1f} s)")
            check(len(provider.calls) == before, "neither run reached the provider")
    finally:
        mcp.kill()

    export = gw.export()
    rust, py, output = gw.verify(export)
    print(output.strip())
    check(rust, "undenia-verify: intact")
    check(py, "undenia-verify-py: intact")

    evts = harness.events(export)
    data = {
        kind: [e["data"] for e in evts if e["kind"] == kind]
        for kind in ("llm.request", "llm.response", "mcp.call", "mcp.result")
    }
    check(
        [d["model"] for d in data["llm.request"]] == [CHAT] * 4 + [RESPONSES, FAIL],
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
    check(
        all(e["agent"]["id"] == "continue-alice" for e in calls), "attributed to the gateway token"
    )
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
