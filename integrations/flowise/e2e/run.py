# SPDX-License-Identifier: Apache-2.0
"""End-to-end check: Flowise → undenia-gateway → fake providers and MCP server.

Runs the official Flowise image with PostgreSQL and the shipped ``config/``,
on loopback, and asks through its API:

* a chatflow (Tool Agent) and an agentflow, each with two MCP tools, one of
  which fails;
* an OpenAI and an Anthropic model without a base path, which go through the
  gateway thanks to the environment;
* a model call that the provider refuses, and a refused gateway token.

Then it stops the gateway: nothing reaches the provider. The journal is
exported and checked with ``undenia-verify`` and ``undenia-verify-py``, call by
call, and searched for every text and secret of the run.

Usage (from integrations/flowise, after ``cargo build -p undenia-gateway -p
undenia-verify`` at the repository root; needs Docker)::

    uv sync --locked
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug --version tested

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import fakes
import flowise
import harness

AGENT = "flowise-prod"
MODEL, CLAUDE = "gpt-e2e", "claude-e2e"
NAMES = ("chatflow", "agentflow", "openai", "anthropic", "failed", "refused", "down")
TEXTS = {n: f"CANARY-{n}-{os.urandom(6).hex()}" for n in NAMES}


def check(condition: bool, message: str) -> None:
    print(("ok   " if condition else "FAIL ") + message, flush=True)
    if not condition:
        raise SystemExit(1)


def fails(app: flowise.Flowise, flow: str, question: str) -> bool:
    """Whether the flow gives no answer: an error, or Flowise still trying after 20 s."""
    try:
        app.ask(flow, question, timeout=20)
    except (RuntimeError, TimeoutError):
        return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--version", default="tested", help="lowest, tested or latest")
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()

    ref = flowise.image(args.version)
    print(f"     {ref}")
    key = "provider-key-TEST-" + os.urandom(6).hex()
    provider, mcp = fakes.provider(key), fakes.mcp_server()
    gw = harness.Gateway(
        args.bin_dir.resolve(), provider.server_address[1], key, mcp.server_address[1]
    )
    print(f"work directory: {gw.work}")
    token = gw.token(AGENT)
    with flowise.Flowise(ref, flowise.environment(gw.url, token)) as app:
        openai, anthropic = app.credential(token), app.credential(token, "anthropic")
        tools = flowise.mcp_config(gw.url)
        # The model as the guide sets it, and as it is without a base path.
        model = {"modelName": MODEL, "basepath": f"{gw.url}/openai/v1", "streaming": True}
        plain = {"modelName": MODEL, "streaming": False}
        with gw:
            flow = app.chatflow(model, openai, tools, fakes.TOOLS)
            check(TEXTS["chatflow"] in app.ask(flow, TEXTS["chatflow"]), "a chatflow answers")
            flow = app.agentflow(model, openai, tools, fakes.TOOLS)
            check(TEXTS["agentflow"] in app.ask(flow, TEXTS["agentflow"]), "an agentflow answers")
            flow = app.agentflow(plain, openai)
            check(
                TEXTS["openai"] in app.ask(flow, TEXTS["openai"]),
                "an OpenAI model without a base path answers",
            )
            claude = {"modelName": CLAUDE, "streaming": False}
            flow = app.agentflow(claude, anthropic, node="chatAnthropic")
            check(
                TEXTS["anthropic"] in app.ask(flow, TEXTS["anthropic"]),
                "an Anthropic model answers",
            )
            flow = app.agentflow({**plain, "modelName": fakes.FAILING_MODEL}, openai)
            check(fails(app, flow, TEXTS["failed"]), "a refused model call fails the flow")
            flow = app.agentflow(plain, app.credential("not-a-token"))
            check(fails(app, flow, TEXTS["refused"]), "a refused token fails the flow")
        flow = app.agentflow(plain, openai)
        check(fails(app, flow, TEXTS["down"]), "a stopped gateway leaves the flow without answer")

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
    good = [d for d in data["llm.response"] if d["status"] == 200]
    check([d["model"] for d in good] == [MODEL] * 7 + [CLAUDE], "8 answered model calls")
    check(all(d["tokens_in"] == 11 and d["tokens_out"] == 7 for d in good), "with their tokens")
    bad = [d for d in data["llm.response"] if d["status"] != 200]
    check(
        len(bad) >= 1 and all((d["model"], d["status"]) == (fakes.FAILING_MODEL, 500) for d in bad),
        "the refused model call, and each time Flowise tried again",
    )
    check([d["tool"] for d in data["mcp.call"]] == fakes.TOOLS * 2, "4 tool calls")
    check(
        [d["status"] for d in data["mcp.result"]] == ["ok", "tool_error"] * 2, "with their outcome"
    )
    check({d["server"] for d in data["mcp.call"]} == {"records"}, "and their server")
    calls = [e for e in evts if e["kind"] in data]
    check(all(e["agent"]["id"] == AGENT for e in calls), "attributed to the gateway token")
    check(
        all(e["data"].get("source") != "declared" for e in calls),
        "observed by the gateway, not declared",
    )

    raw = export.read_bytes()
    texts = ["CANARY", "canary", "answer: ", "result: ", fakes.PROVIDER_ERROR, key, token]
    found = [i for i, text in enumerate(texts) if text.encode() in raw]
    check(not found, "the export holds no text, address, key or token of the run")

    if not args.keep:
        gw.cleanup()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
