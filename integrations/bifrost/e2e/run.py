# SPDX-License-Identifier: Apache-2.0
"""End-to-end check: Bifrost (official image) → undenia-gateway → verified export.

On loopback only: a fake provider and a fake MCP server, Bifrost with
``examples/config.json``, and undenia-gateway, which receives Bifrost's spans
and also proxies its model calls. Sends a model call, a streamed one, a failed
one, one with a wrong virtual key, a tool call and a failed tool call; then the
same with a refused token and with the receiver down: Bifrost must keep serving.

The export is checked with ``undenia-verify`` and ``undenia-verify-py``, then
event by event, and searched for every text, key and token of the run.

Usage (from integrations/bifrost, after ``cargo build -p undenia-gateway
-p undenia-verify`` at the repository root; needs Docker)::

    uv run --locked python e2e/run.py --bin-dir ../../target/debug --bifrost tested

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

import fakes
import harness
from bifrost import Bifrost, image

PROMPTS = {n: f"CANARY-{n}-{os.urandom(6).hex()}" for n in ("chat", "stream", "failed", "refused")}
NOTES = {n: f"CANARY-{n}-{os.urandom(6).hex()}" for n in ("lookup", "charge")}


def check(condition: bool, message: str) -> None:
    print(("ok   " if condition else "FAIL ") + message)
    if not condition:
        raise SystemExit(1)


def traffic(bf: Bifrost, label: str) -> None:
    started = time.monotonic()
    status, body = bf.chat(PROMPTS["chat"])
    check(status == 200 and PROMPTS["chat"] in body, f"{label}: a model call is answered")
    status, body = bf.chat(PROMPTS["stream"], stream=True)
    check(status == 200 and "[DONE]" in body, f"{label}: a streamed model call is answered")
    status, _ = bf.chat(PROMPTS["failed"], model=fakes.FAILING_MODEL)
    check(status >= 500, f"{label}: the provider's failure comes back")
    status, _ = bf.chat(PROMPTS["refused"], key="sk-bf-wrong")
    check(status == 401, f"{label}: a wrong virtual key is refused")
    status, body = bf.tool("lookup_invoice", NOTES["lookup"])
    check(status == 200 and NOTES["lookup"] in body, f"{label}: a tool call is answered")
    status, body = bf.tool("charge_card", NOTES["charge"])
    check(status == 200 and NOTES["charge"] in body, f"{label}: a failed tool call comes back")
    check(time.monotonic() - started < 10, f"{label}: nothing is held up")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--bifrost", default="tested", help="lowest, tested or latest")
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    ref = image(args.bifrost)
    print(f"     {ref}")

    provider_key = "provider-key-TEST-" + os.urandom(6).hex()
    virtual_key = "sk-bf-" + os.urandom(16).hex()
    provider, mcp = fakes.provider(provider_key), fakes.mcp_server()
    gw = harness.Gateway(args.bin_dir.resolve(), provider.server_address[1], provider_key)
    print(f"work directory: {gw.work}")
    token = gw.token("bifrost-prod")
    dead = f"http://127.0.0.1:{harness.free_port()}"

    def bifrost(receiver: str, bearer: str) -> Bifrost:
        env = {
            # Model calls through the gateway's LLM proxy, with the gateway token.
            "OPENAI_API_KEY": token,
            "UNDENIA_OTLP_URL": f"{receiver}/v1/otlp/traces",
            "UNDENIA_AUTHORIZATION": f"Bearer {bearer}",
        }
        url = f"http://127.0.0.1:{mcp.server_address[1]}/mcp"
        return Bifrost(ref, f"{gw.url}/openai", url, env, virtual_key)

    with gw:
        with bifrost(gw.url, token) as bf:
            traffic(bf, "recorded")
            time.sleep(2)
        with bifrost(gw.url, "not-a-token") as bf:
            traffic(bf, "token refused")
        with bifrost(dead, token) as bf:
            traffic(bf, "receiver down")

    export = gw.export()
    rust, py, output = gw.verify(export)
    print(output.strip())
    check(rust, "undenia-verify: intact")
    check(py, "undenia-verify-py: intact")

    raw = export.read_bytes()
    texts = [*PROMPTS.values(), *NOTES.values(), fakes.PROVIDER_ERROR, "CANARY"]
    found = [
        i for i, v in enumerate([*texts, provider_key, virtual_key, token]) if v.encode() in raw
    ]
    check(not found, "the export holds no text or secret of the run")

    evts = harness.events(export)
    mine = harness.declared(evts, "bifrost")
    data = {k: [e["data"] for e in mine if e["kind"] == k] for k in {e["kind"] for e in mine}}
    check(sorted(data) == ["llm.request", "llm.response", "mcp.call", "mcp.result"], "4 kinds")
    check([len(v) for v in data.values()].count(3) == 2, "3 model calls declared, each once")
    check(len(data["mcp.call"]) == len(data["mcp.result"]) == 2, "2 tool calls declared")
    check(all(e["agent"]["id"] == "bifrost-prod" for e in mine), "attributed to the token")
    check(
        all(
            e["data"].get("declared_agent_id") == "vk-support"
            and e["data"].get("declared_agent_name") == "support-bot"
            for e in mine
        ),
        "the virtual key is the claimed agent",
    )
    answers = data["llm.response"]
    check(
        [bool(r.get("error")) for r in answers] == [False, False, True], "the failure has an error"
    )
    check(not any("body_missing" in r for r in data["llm.request"]), "requests are hashed")
    check(not any("body_missing" in r for r in answers[:2]), "answers are hashed, streamed or not")
    check(all(r["tokens_out"] == 7 for r in answers[:2]), "token counts are kept")
    tools = [c["tool"] for c in data["mcp.call"]]
    check(tools == ["billing-lookup_invoice", "billing-charge_card"], "the tools are named")
    check(not any("args_missing" in c for c in data["mcp.call"]), "arguments are hashed")
    results = [(r["server"], r.get("error")) for r in data["mcp.result"]]
    # Bifrost names the MCP server and marks a failed tool from 2.2 on.
    if args.bifrost == "lowest":
        check(results == [("mcp", None)] * 2, "2.0: neither the server nor the failure is known")
    else:
        check(results == [("billing", None), ("billing", "tool_failed")], "server and failure kept")
    observed = [
        e["data"]["model"]
        for e in evts
        if e["kind"] == "llm.request" and e["data"].get("source") != "declared"
    ]
    # Bifrost also asks the provider for its list of models when it starts.
    calls = [m for m in observed if m]
    check(len(calls) == 9, "the gateway also recorded the 9 model calls it proxied")

    if not args.keep:
        gw.cleanup()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
