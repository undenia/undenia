# SPDX-License-Identifier: Apache-2.0
"""End-to-end check: Aider → undenia-gateway → fake provider, verified export.

Runs the real Aider headless, with the shipped ``config/aider.conf.yml`` and
the gateway token as its key, on loopback only:

* a change (main model), committed with a message of the weak model;
* the same, streamed;
* a model call the provider refuses;
* a refused gateway token, and a gateway that is down: Aider changes nothing
  and nothing reaches the provider.

The gateway journal is then exported and checked with ``undenia-verify`` and
``undenia-verify-py``; the script asserts the model calls recorded and that no
prompt, code, commit message, key or token leaked.

Usage (from integrations/aider, after ``cargo build -p undenia-gateway -p
undenia-verify`` at the repository root)::

    uv sync --locked
    uv tool install --python 3.12 aider-chat==0.86.2
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_provider
import harness
import session

PROVIDER_KEY = "provider-key-TEST-" + os.urandom(6).hex()
PROMPT = "CANARY-PROMPT-7103 sum the invoice of alice"
MODELS = [fake_provider.MODEL, fake_provider.WEAK_MODEL]


def check(condition: bool, message: str) -> None:
    print(("ok   " if condition else "FAIL ") + message, flush=True)
    if not condition:
        raise SystemExit(1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    command = session.aider()
    if command is None:
        raise SystemExit("aider not found (set AIDER)")
    version = subprocess.run([command, "--version"], check=True, capture_output=True, text=True)
    print(f"     {version.stdout.strip()}")

    port = harness.free_port()
    provider = fake_provider.start(port, PROVIDER_KEY)
    gw = harness.Gateway(args.bin_dir.resolve(), port, PROVIDER_KEY)
    print(f"work directory: {gw.work}")
    token = gw.token("aider-alice")

    with gw:
        for name, extra in (("change", ()), ("streamed", ("--stream",))):
            run = session.run(gw.work / name, gw.url, token, PROMPT, *extra)
            check(run.code == 0, f"{name}: aider runs ({run.seconds:.1f} s)")
            check("return sum(items)" in run.source, f"{name}: the file is edited")
            check(run.commits == [fake_provider.COMMIT, "start"], f"{name}: it is committed")
            check(token not in run.files, f"{name}: aider writes the token in no file")
        failing = ("--model", f"openai/{fake_provider.FAIL_MODEL}")
        run = session.run(gw.work / "refused", gw.url, token, PROMPT, *failing)
        check(run.source == fake_provider.SOURCE, "refused model call: the file is unchanged")
        before = len(provider.calls)
        run = session.run(gw.work / "token", gw.url, "not-a-token", PROMPT)
        check(run.source == fake_provider.SOURCE, "refused token: the file is unchanged")
        dead = f"http://127.0.0.1:{harness.free_port()}"
        # Aider retries a connection error for about a minute: one try is enough here.
        run = session.run(gw.work / "down", dead, token, PROMPT, "--timeout", "2")
        check(run.source == fake_provider.SOURCE, "gateway down: the file is unchanged")
        check(len(provider.calls) == before, "neither run reached the provider")

    export = gw.export()
    rust, py, output = gw.verify(export)
    print(output.strip())
    check(rust, "undenia-verify: intact")
    check(py, "undenia-verify-py: intact")

    evts = harness.events(export)
    requests = [e for e in evts if e["kind"] == "llm.request"]
    responses = [e["data"] for e in evts if e["kind"] == "llm.response"]
    check(
        [e["data"]["model"] for e in requests] == [*MODELS, *MODELS, fake_provider.FAIL_MODEL],
        "5 model calls recorded: main and weak model, twice, then the refused one",
    )
    check(
        all(e["agent"]["id"] == "aider-alice" for e in requests),
        "attributed to the gateway token",
    )
    check([r["status"] for r in responses] == [200, 200, 200, 200, 400], "with their status")
    check(
        [r["tokens_in"] > 0 for r in responses[:4]] == [True, True, False, True],
        "token counts recorded, except for the streamed answer",
    )
    check(
        all(e["data"].get("source") != "declared" for e in requests),
        "observed by the gateway, not declared",
    )

    raw = export.read_bytes()
    must_not_leak = {
        "canary prefix": "CANARY-",
        "text of the prompt": "sum the invoice",
        "code": "return sum(items)",
        "provider key": PROVIDER_KEY,
        "gateway token": token,
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")
        check(json.dumps(value).encode() not in raw, f"export does not contain the {label} (JSON)")

    if not args.keep:
        gw.cleanup()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
