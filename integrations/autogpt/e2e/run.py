# SPDX-License-Identifier: Apache-2.0
"""End-to-end check: AutoGPT → undenia-gateway → fake providers and MCP server.

Runs the official all-in-one image with the shipped ``config/``, on loopback,
and through its API:

* runs agents with an AI Text Generator block, with an OpenAI and an Anthropic
  model;
* runs agents with an MCP Tool block, on a tool that answers and one that fails;
* asks the chat;
* runs a model call that the provider refuses, and one with a refused token.

Then it stops the gateway: nothing reaches the provider. The journal is
exported and checked with ``undenia-verify`` and ``undenia-verify-py``, call by
call, and searched for every text and secret of the run.

Usage (from integrations/autogpt, after ``cargo build -p undenia-gateway -p
undenia-verify`` at the repository root; needs Docker)::

    uv sync --locked
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug --version tested

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable
from pathlib import Path

import autogpt
import fakes
import harness

AGENT = "autogpt-prod"
GPT, CLAUDE = "gpt-5-mini-2025-08-07", "claude-haiku-4-5-20251001"
NAMES = ("openai", "anthropic", "lookup", "charge", "chat", "refused", "down")
TEXTS = {n: f"CANARY-{n}-{os.urandom(6).hex()}" for n in NAMES}
TEXTS["failed"] = f"CANARY-{fakes.FAIL}-{os.urandom(6).hex()}"


def check(condition: bool, message: str) -> None:
    print(("ok   " if condition else "FAIL ") + message, flush=True)
    if not condition:
        raise SystemExit(1)


def fails(action: Callable[[], str]) -> bool:
    """Whether the run of an agent gives no answer."""
    try:
        action()
    except (RuntimeError, TimeoutError):
        return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--version", default="tested", help="lowest, tested or latest")
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()

    ref = autogpt.image(args.version)
    print(f"     {ref}")
    key = "provider-key-TEST-" + os.urandom(6).hex()
    provider, mcp = fakes.provider(key), fakes.mcp_server()
    gw = harness.Gateway(
        args.bin_dir.resolve(),
        provider.server_address[1],
        key,
        mcp.server_address[1],
        autogpt.host_address(),
    )
    print(f"work directory: {gw.work}")
    token = gw.token(AGENT)
    env = autogpt.environment(gw.url, token)
    with gw, autogpt.AutoGPT(ref, env, gw.cert) as app:
        openai, anthropic = app.credential(token), app.credential(token, "anthropic")
        check(
            TEXTS["openai"] in app.ask_block(GPT, openai, TEXTS["openai"]),
            "an AI block with an OpenAI model answers",
        )
        check(
            TEXTS["anthropic"] in app.ask_block(CLAUDE, anthropic, TEXTS["anthropic"]),
            "an AI block with an Anthropic model answers",
        )
        url = f"{gw.url}/mcp/records"
        stored = app.mcp_credential(url, token)
        lookup, charge = app.mcp_tools(url)
        check([lookup["name"], charge["name"]] == fakes.TOOLS, "the MCP block lists the tools")
        check(
            TEXTS["lookup"] in app.call_tool(url, stored, lookup, TEXTS["lookup"]),
            "an MCP block answers",
        )
        check(
            fails(lambda: app.call_tool(url, stored, charge, TEXTS["charge"])),
            "a failed tool fails its block",
        )
        streamed = app.chat(TEXTS["chat"])
        check("answer: " in streamed and TEXTS["chat"] in streamed, "the chat answers")
        check(
            fails(lambda: app.ask_block(CLAUDE, anthropic, TEXTS["failed"])),
            "a refused model call fails the block",
        )
        refused = app.credential("not-a-token", "anthropic")
        check(
            fails(lambda: app.ask_block(CLAUDE, refused, TEXTS["refused"])),
            "a refused token fails the block",
        )
        gw.stop()
        check(
            fails(lambda: app.ask_block(CLAUDE, anthropic, TEXTS["down"])),
            "a stopped gateway leaves the block without answer",
        )
    check(
        not any(TEXTS["down"].encode() in raw for raw in provider.seen),
        "and nothing reaches the provider",
    )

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
    # AutoGPT also names chats, sums up runs and keeps a memory, with the models of
    # the shipped file.
    side = {v for k, v in env.items() if k.endswith("_MODEL")}
    chat = [d for d in data["llm.response"] if d["model"] == env["CHAT_FAST_STANDARD_MODEL"]]
    check(
        bool(chat) and all(d["status"] == 200 for d in chat),
        "the model calls of the chat and of the run summaries",
    )
    claude = [d for d in data["llm.response"] if d["model"] == CLAUDE]
    check(
        claude[0]["status"] == 200 and {d["status"] for d in claude[1:]} == {500},
        "the Anthropic call, and the refused one",
    )
    other = [
        d
        for d in data["llm.response"]
        if d["model"] not in {*side, CLAUDE} and "embedding" not in d["model"]
    ]
    check([d["status"] for d in other] == [200], "the OpenAI call")
    check(
        all(d["tokens_in"] == 11 and d["tokens_out"] == 7 for d in (*other, claude[0], *chat)),
        "with their tokens",
    )
    check([d["tool"] for d in data["mcp.call"]] == fakes.TOOLS, "2 tool calls")
    check([d["status"] for d in data["mcp.result"]] == ["ok", "tool_error"], "with their outcome")
    check({d["server"] for d in data["mcp.call"]} == {"records"}, "and their server")
    calls = [e for e in evts if e["kind"] in data]
    check(all(e["agent"]["id"] == AGENT for e in calls), "attributed to the gateway token")
    check(
        all(e["data"].get("source") != "declared" for e in calls),
        "observed by the gateway, not declared",
    )

    raw = export.read_bytes()
    texts = ["CANARY", "canary", "answer: ", "result: ", key, token]
    found = [i for i, text in enumerate(texts) if text.encode() in raw]
    check(not found, "the export holds no text, address, key or token of the run")

    if not args.keep:
        gw.cleanup()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
