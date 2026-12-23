# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the agentgateway setups with a real undenia-gateway.

For each setup (``otel``, ``otel-content``, ``chain``), starts fake upstreams
(an OpenAI-compatible provider, an MCP server, an A2A agent), undenia-gateway
and the real agentgateway (release binary, official image or the Compose
example), sends model, MCP and A2A calls through agentgateway, exports the
gateway's journal and checks:

- the events of the mapping table, attributed as documented;
- the export verifies as intact with ``undenia-verify`` and ``undenia-verify-py``;
- no prompt, answer, tool argument or result, key or token appears in clear
  in the export, nor in the gateway's or agentgateway's logs.

``--capture DIR`` instead sends agentgateway's spans to a local OTLP endpoint
and writes each request (protobuf) to DIR: the fixtures of the tests.

    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug \\
        --agentgateway bin:/tmp/agw/agentgateway
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import checks
import fakes
import harness
import scenario


def agw_version(mode: str) -> str:
    kind, _, target = mode.partition(":")
    if kind == "bin":
        out = subprocess.run([target, "-V"], check=True, capture_output=True, text=True)
        return out.stdout.strip().split()[-1].lstrip("v")
    m = re.search(r":v?(\d+\.\d+\.\d+)", Path(target).read_text() if kind == "compose" else target)
    if m is None:
        raise ValueError(f"cannot tell the agentgateway version of {mode}")
    return m.group(1)


def secrets(setup: scenario.Setup) -> dict[str, str]:
    """Values that must never appear in clear: content, keys and tokens."""
    values = {**fakes.MARKS, **scenario.CLIENT_MARKS}
    values["provider_key"] = scenario.PROVIDER_KEY
    values["billing_bot_id"] = scenario.BILLING_BOT_ID
    values.update(setup.tokens)
    return values


def run_setup(name: str, mode: str, bin_dir: Path, work: Path, version: str) -> list[str]:
    setup = scenario.Setup(name, mode, bin_dir, work)
    problems: list[str] = []
    try:
        setup.start()
        t0 = time.monotonic()
        answers = scenario.run_traffic(setup.client(), a2a=name != "chain")
        elapsed = time.monotonic() - t0
        if answers["chat"][0] != 200 or answers["lookup"].get("result") is None:
            problems.append(f"{name}: calls through agentgateway failed: {answers}")
        if name != "chain" and answers["a2a"][0] != 200:
            problems.append(f"{name}: A2A call through agentgateway failed")
        if name == "chain":
            refused = answers["refund"].get("result", {})
            if not refused.get("isError") or any(
                "refund_payment" in b.decode(errors="replace") for b in setup.up.mcp_rec.bodies()
            ):
                problems.append("chain: the gateway's deny policy did not stop refund_payment")
        setup.stop()
        if setup.gateway is None or setup.agw is None:
            raise RuntimeError("setup not started")
        raw = setup.gateway.export()
        export = work / f"export-{name}.jsonl"
        export.write_bytes(raw)
        rust_ok, py_ok, out = setup.gateway.verify(export)
        if not (rust_ok and py_ok):
            problems.append(f"{name}: export does not verify (rust={rust_ok}, py={py_ok}): {out}")
        events = checks.load_events(raw)
        if name == "chain":
            problems += checks.check_chain(
                events,
                mcp_agent=scenario.CHAIN_MCP_AGENT,
                models_agent=scenario.CHAIN_MODELS_AGENT,
                tool_args=scenario.TOOL_ARGS,
            )
        else:
            problems += checks.check_otel(
                events,
                agw_version=version,
                content=name == "otel-content",
                token_agent=scenario.OTEL_TOKEN_AGENT,
                declared_agent=scenario.DECLARED_AGENT,
                prompt=scenario.CLIENT_MARKS["prompt"],
                tool_args=scenario.TOOL_ARGS,
            )
        found = checks.leaks(raw, secrets(setup))
        if found:
            problems.append(f"{name}: in clear in the export: {found}")
        logs = setup.gateway.logs() + setup.agw.log.read_bytes()
        found = checks.leaks(logs, {**setup.tokens, "provider_key": scenario.PROVIDER_KEY})
        if found:
            problems.append(f"{name}: secrets in the logs: {found}")
        n = len(checks.calls(events))
        print(f"{name}: {n} call events, export intact, {elapsed:.2f}s of traffic")
    finally:
        setup.close()
    return [p if p.startswith(name) else f"{name}: {p}" for p in problems]


def capture(mode: str, bin_dir: Path, work: Path, dest: Path, version: str) -> None:
    setup = scenario.Setup("otel-content", mode, bin_dir, work, capture=True)
    try:
        setup.start()
        scenario.run_traffic(setup.client(), a2a=True)
        setup.stop()
    finally:
        setup.close()
    bodies = setup.up.otlp_rec.bodies("/v1/traces")
    if not bodies:
        raise SystemExit("agentgateway sent no spans")
    dest.mkdir(parents=True, exist_ok=True)
    for old in dest.glob(f"agentgateway-{version}-*.pb"):
        old.unlink()
    for i, body in enumerate(bodies):
        (dest / f"agentgateway-{version}-{i:02d}.pb").write_bytes(body)
    n = sum(len(checks.otlp_spans(b)) for b in bodies)
    print(f"captured {len(bodies)} requests ({n} spans) from agentgateway {version} in {dest}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--bin-dir", type=Path, required=True, help="undenia-gateway and undenia-verify"
    )
    ap.add_argument(
        "--agentgateway",
        required=True,
        help="bin:<path>, docker:<image> or compose:<compose file> (chain setup only)",
    )
    ap.add_argument("--setup", default=",".join(scenario.SETUPS))
    ap.add_argument("--version", help="agentgateway version (default: asked to the binary)")
    ap.add_argument("--capture", type=Path, help="write agentgateway's OTLP requests here")
    ap.add_argument("--work", type=Path)
    args = ap.parse_args()
    mode = args.agentgateway
    version = args.version or agw_version(mode)
    work = args.work or Path(tempfile.mkdtemp(prefix="undenia-agw-e2e-"))
    print(f"agentgateway {version} ({mode}), work dir {work}")
    if args.capture:
        capture(mode, args.bin_dir, work / "capture", args.capture, version)
        return 0
    problems: list[str] = []
    for name in args.setup.split(","):
        if name not in scenario.SETUPS:
            raise SystemExit(f"unknown setup {name!r}")
        if mode.startswith("compose:") and name != "chain":
            raise SystemExit("the Compose example runs the chain setup")
        problems += run_setup(name, mode, args.bin_dir, work / name, version)
    for p in problems:
        print(f"FAIL {p}", file=sys.stderr)
    if not problems:
        print("all checks passed")
    return 1 if problems else 0


if __name__ == "__main__":
    harness.free_port()  # fail early if loopback is unusable
    sys.exit(main())
