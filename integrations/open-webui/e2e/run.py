# SPDX-License-Identifier: Apache-2.0
"""End-to-end check: Open WebUI → the filter → undenia-gateway → verified export.

On loopback only: a fake provider, a fake MCP server, a real Open WebUI with the
filter installed through its API, and undenia-gateway behind TLS. Sends API calls
(plain, streamed, failed) and browser chats (plain; with two workspace tools and
two MCP tools, one of each failing), then the same chat with a refused token and
with the gateway unreachable: Open WebUI must keep answering.

The export is checked with ``undenia-verify`` and ``undenia-verify-py``, then
event by event, and searched for every text, name and secret of the run.

Usage (from integrations/open-webui, after ``cargo build -p undenia-gateway
-p undenia-verify`` at the repository root)::

    export OPEN_WEBUI_BIN=$(e2e/install_open_webui.sh tested /tmp/open-webui)
    uv run --locked python e2e/run.py --bin-dir ../../target/debug

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

from undenia.client import content_sha256

import fakes
import harness
import openwebui
from openwebui import OpenWebUI
from tls import TlsTerminator, certificate

NAMES = ("api", "stream", "failed", "chat", "tools", "refused", "down")
TEXTS = {n: f"CANARY-{n}-{os.urandom(6).hex()}" for n in NAMES}


def check(condition: bool, message: str) -> None:
    print(("ok   " if condition else "FAIL ") + message)
    if not condition:
        raise SystemExit(1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()

    key = "provider-key-TEST-" + os.urandom(6).hex()
    provider, mcp = fakes.provider(key), fakes.mcp_server()
    urls = [f"http://127.0.0.1:{s.server_address[1]}" for s in (provider, mcp)]
    gw = harness.Gateway(args.bin_dir.resolve())
    print(f"work directory: {gw.work}")
    token = gw.token("open-webui-prod")
    cert, cert_key = certificate(gw.work)
    tls_port = harness.free_port()
    TlsTerminator(cert, cert_key, tls_port, gw.port).start()
    valves = {"endpoint": f"https://localhost:{tls_port}", "token": token, "record_user": True}

    with gw, OpenWebUI(f"{urls[0]}/v1", key, f"{urls[1]}/mcp", cert) as ui:
        ui.install_filter(valves)
        status, body = ui.api(TEXTS["api"])
        check(status == 200 and TEXTS["api"] in body, "an API call is answered")
        status, body = ui.api(TEXTS["stream"], stream=True)
        check(status == 200 and "[DONE]" in body, "a streamed API call is answered")
        status, _ = ui.api(TEXTS["failed"], model=fakes.FAILING_MODEL)
        check(status >= 400, "the provider's failure comes back")
        plain = ui.chat(TEXTS["chat"])
        check(TEXTS["chat"] in plain["content"], "a chat is answered")
        chat = ui.chat(TEXTS["tools"], ["billing", "server:mcp:ledger"])
        check(TEXTS["tools"] in chat["content"], "a chat with four tools is answered")
        time.sleep(1.5)
        ui.set_valves({**valves, "token": "not-a-token"})
        answer = ui.chat(TEXTS["refused"], ["billing"])
        check(TEXTS["refused"] in answer["content"], "a refused token does not stop a chat")
        ui.set_valves({**valves, "endpoint": f"https://localhost:{harness.free_port()}"})
        started = time.monotonic()
        answer = ui.chat(TEXTS["down"], ["billing"])
        check(TEXTS["down"] in answer["content"], "an unreachable gateway does not stop a chat")
        check(time.monotonic() - started < 10, "nor hold it up")
        check("Undenia filter:" not in ui.logs(), "the filter had no error of its own")

    export = gw.export()
    rust, py, output = gw.verify(export)
    print(output.strip())
    check(rust, "undenia-verify: intact")
    check(py, "undenia-verify-py: intact")

    raw = export.read_bytes()
    secrets = [*TEXTS.values(), "CANARY", fakes.TOOL_ERROR, key, token, ui.session, ui.user_id]
    found = [i for i, v in enumerate([*secrets, "Alice"]) if v.encode() in raw]
    check(not found, "the export holds no text, name or secret of the run")
    check(openwebui.EMAIL.encode() not in raw, "nor the user's address")
    check(openwebui.PASSWORD.encode() not in raw, "nor their password")

    mine = harness.declared(harness.events(export), "open-webui")
    data = {k: [e["data"] for e in mine if e["kind"] == k] for k in {e["kind"] for e in mine}}
    requests, answers = data["llm.request"], data["llm.response"]
    check([r["model"] for r in requests].count("gpt-e2e") == 4, "4 answered exchanges")
    ids = [r["request_id"] for r in requests]
    check(len(requests) == 5 and len(set(ids)) == 5, "and the failed one, each once")
    lost = {r["request_id"] for r in requests} - {a["request_id"] for a in answers}
    failed = {r["request_id"] for r in requests if r["model"] == fakes.FAILING_MODEL}
    check(lost == failed, "the failed exchange is the only one without an answer")
    check(len(answers) == 4, "4 answers")
    check(all(e["agent"]["id"] == "open-webui-prod" for e in mine), "attributed to the token")
    user = content_sha256(ui.user_id)
    check(all(e["data"].get("user_sha256") == user for e in mine), "the user is hashed")
    last = answers[-1]
    check(last["conversation_id"] == chat["chat_id"], "the chat is named")
    check(last["model_calls"] == 5, "the last answer took 5 calls to the provider")
    check(last["tokens_in"] == 55 and last["tokens_out"] == 35, "and their tokens are added up")
    calls, results = data["mcp.call"], data["mcp.result"]
    check([c["tool"] for c in calls] == list(fakes.TOOLS), "4 tool calls declared, in order")
    check(all(c["request_id"] == last["request_id"] for c in calls), "tied to the answer")
    servers = ["open-webui:local"] * 2 + ["server:mcp:ledger"] * 2
    check([c["server"] for c in calls] == servers, "with their servers")
    check([r.get("error") for r in results] == [None, "tool_failed"] * 2, "failures are kept")
    arguments = content_sha256({"note": TEXTS["tools"]})
    check(all(c["args_sha256"] == arguments for c in calls), "the arguments can be matched")

    if not args.keep:
        gw.cleanup()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
