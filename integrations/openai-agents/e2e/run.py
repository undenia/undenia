# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the OpenAI Agents SDK connector (#55).

Starts, on loopback only:

    fake OpenAI provider ◀── undenia-gateway ◀── OpenAI Agents SDK run (this process)
                                   ▲                    │
                                   └─ TLS terminator ◀──┘ declared events (UndeniaTracingProcessor)

The agents' OpenAI client points at the gateway's ``/openai/v1`` route with
a gateway token, so the gateway records what really leaves for the provider.
The tracing processor declares each generation, tool call, handoff and
guardrail to the same gateway (``POST /v1/declared``) with the same token.
At the end the gateway journal is exported and checked with both
verifiers, and the script asserts that the declared events are there,
attributed to the token's agent, and that no prompt, answer, argument,
result or key leaked.

Usage, from integrations/openai-agents, after
``cargo build -p undenia-gateway -p undenia-verify`` at the repository root::

    uv sync
    uv run python e2e/run.py --bin-dir ../../target/debug

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from agents import (  # noqa: E402
    Agent,
    GuardrailFunctionOutput,
    InputGuardrailTripwireTriggered,
    OpenAIChatCompletionsModel,
    OpenAIResponsesModel,
    RunConfig,
    Runner,
    function_tool,
    input_guardrail,
)
from openai import AsyncOpenAI  # noqa: E402
from tests.fake_openai import (  # noqa: E402
    ANSWER_TEXT,
    FAIL_MODEL,
    TOOL_ARG_VALUE,
    FakeOpenAIHandler,
    serve,
)

import openai_agents_undenia  # noqa: E402

PROMPT_TEXT = "PROMPT-MARK-2290 plan the payroll review of erin"
RESULT_TEXT = "RESULT-MARK-6157 erin earns plenty"
PROVIDER_KEY = "provider-key-TEST-0002"


def free_ports(count: int) -> list[int]:
    """Distinct free loopback ports (all held open together, so none repeats)."""
    socks = [socket.socket() for _ in range(count)]
    try:
        for s in socks:
            s.bind(("127.0.0.1", 0))
        return [int(s.getsockname()[1]) for s in socks]
    finally:
        for s in socks:
            s.close()


class TlsTerminator:
    """HTTPS on ``tls_port`` forwarded to plain HTTP on ``target_port``.

    The SDK only talks HTTPS to a gateway; in production a reverse proxy does this.
    """

    def __init__(self, cert: Path, key: Path, tls_port: int, target_port: int) -> None:
        self.ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        self.ctx.load_cert_chain(cert, key)
        self.tls_port = tls_port
        self.target_port = target_port
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, daemon=True)

    async def _pipe(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(Exception):
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        with contextlib.suppress(Exception):
            writer.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up_reader, up_writer = await asyncio.open_connection("127.0.0.1", self.target_port)
        await asyncio.gather(self._pipe(reader, up_writer), self._pipe(up_reader, writer))

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(
            asyncio.start_server(self._handle, "127.0.0.1", self.tls_port, ssl=self.ctx)
        )
        self.loop.run_forever()

    def start(self) -> None:
        self.thread.start()


def wait_http(url: str, timeout: float = 60.0, log: Path | None = None) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(url, timeout=2).read()
        except urllib.error.HTTPError:
            return  # the server answers
        except OSError:
            time.sleep(0.5)
        else:
            return
    if log is not None and log.exists():
        print(log.read_text(errors="replace")[-4000:])
    raise SystemExit(f"timeout waiting for {url}")


def check(condition: bool, message: str) -> None:
    print(("ok   " if condition else "FAIL ") + message)
    if not condition:
        raise SystemExit(1)


@contextlib.contextmanager
def process(args: list[str], env: dict[str, str], log: Path) -> Iterator[subprocess.Popen[bytes]]:
    with log.open("wb") as out:
        proc = subprocess.Popen(args, env=env, stdout=out, stderr=subprocess.STDOUT)
        try:
            yield proc
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()


async def run_agents(gateway_url: str, token: str) -> dict[str, Any]:
    """Run several agent workflows through the gateway, with the connector installed."""
    processor = openai_agents_undenia.install(exclusive=True)  # configured from UNDENIA_* env

    @function_tool
    def payroll_lookup(query: str) -> str:
        """Look up payroll data."""
        return RESULT_TEXT

    @input_guardrail
    async def block_all(ctx: Any, agent: Any, data: Any) -> GuardrailFunctionOutput:
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=True)

    client = AsyncOpenAI(base_url=gateway_url, api_key=token, max_retries=0)
    responses = OpenAIResponsesModel("gpt-e2e", client)
    chat = OpenAIChatCompletionsModel("gpt-e2e-chat", client)
    outcome: dict[str, Any] = {}

    analyst = Agent(name="Payroll analyst", model=responses, tools=[payroll_lookup])
    triage = Agent(name="Triage", model=responses, handoffs=[analyst])
    result = await Runner.run(triage, PROMPT_TEXT, run_config=RunConfig(workflow_name="hr-desk"))
    outcome["responses"] = result.final_output

    streamer = Agent(name="Streamer", model=chat, tools=[payroll_lookup])
    streamed = Runner.run_streamed(streamer, PROMPT_TEXT)
    async for _ in streamed.stream_events():
        pass
    outcome["stream"] = streamed.final_output

    quiet = Agent(name="Quiet", model=responses)
    result = await Runner.run(
        quiet, PROMPT_TEXT, run_config=RunConfig(trace_include_sensitive_data=False)
    )
    outcome["withheld"] = result.final_output

    failing = Agent(name="Failing", model=OpenAIResponsesModel(FAIL_MODEL, client))
    try:
        await Runner.run(failing, PROMPT_TEXT)
        outcome["failed"] = "no error"
    except Exception as exc:
        outcome["failed"] = type(exc).__name__

    guarded = Agent(name="Guarded", model=responses, input_guardrails=[block_all])
    try:
        await Runner.run(guarded, PROMPT_TEXT)
        outcome["guardrail"] = "not triggered"
    except InputGuardrailTripwireTriggered:
        outcome["guardrail"] = "triggered"

    outcome["flushed"] = processor.flush(10.0)
    outcome["stats"] = vars(processor.stats)
    processor.close()

    # Strict mode, Undenia reachable: each call declared before it runs, once.
    strict = openai_agents_undenia.install(exclusive=True, strict=True)
    analyst = Agent(name="Strict analyst", model=responses, tools=[payroll_lookup])
    result = await Runner.run(analyst, PROMPT_TEXT, hooks=strict.run_hooks())
    outcome["strict"] = result.final_output
    outcome["strict_flushed"] = strict.flush(10.0)
    outcome["strict_stats"] = vars(strict.stats)
    strict.close()

    # Strict mode, Undenia unreachable: the run stops before any model call.
    down = openai_agents_undenia.install(
        exclusive=True,
        strict=True,
        endpoint=f"https://localhost:{free_ports(1)[0]}",
        token=os.environ["UNDENIA_TOKEN"],
    )
    refused = Agent(name="Strict down", model=OpenAIResponsesModel(STRICT_DOWN_MODEL, client))
    try:
        await Runner.run(refused, PROMPT_TEXT, hooks=down.run_hooks())
        outcome["strict_down"] = "ran"
    except openai_agents_undenia.UndeniaStrictModeError:
        outcome["strict_down"] = "refused"
    down.close(timeout=1.0)
    return outcome


STRICT_DOWN_MODEL = "gpt-e2e-strict-down"
JS_STRICT_DOWN_MODEL = "gpt-e2e-js-strict-down"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    parser.add_argument(
        "--js",
        action="store_true",
        help="also run the JavaScript connector (js/, built with `pnpm build`) through the gateway",
    )
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    work = Path(tempfile.mkdtemp(prefix="undenia-openai-agents-e2e-"))
    print(f"work directory: {work}")

    provider_port, gw_port, admin_port, tls_port = free_ports(4)
    cert, key = work / "cert.pem", work / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:P-256",
            "-nodes",
            "-subj",
            "/CN=localhost",
            "-days",
            "1",
            "-addext",
            "subjectAltName=DNS:localhost,IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    TlsTerminator(cert, key, tls_port, gw_port).start()

    def keygen() -> str:
        out = subprocess.run([str(gateway_bin), "keygen"], check=True, capture_output=True)
        return out.stdout.decode().strip()

    env = {
        **os.environ,
        "UNDENIA_GATEWAY_SIGNING_KEY": keygen(),
        "UNDENIA_GATEWAY_TOKEN_KEY": keygen(),
        "UNDENIA_GATEWAY_ADMIN_TOKEN": keygen() + keygen(),
        "FAKE_PROVIDER_KEY": PROVIDER_KEY,
    }
    gw_cfg = work / "gateway.yaml"
    gw_cfg.write_text(
        f"""listen: 127.0.0.1:{gw_port}
admin_listen: 127.0.0.1:{admin_port}
data_dir: {work / "gateway-data"}
identity:
  signing_key: {{ env: UNDENIA_GATEWAY_SIGNING_KEY }}
auth:
  token_key: {{ env: UNDENIA_GATEWAY_TOKEN_KEY }}
admin:
  token: {{ env: UNDENIA_GATEWAY_ADMIN_TOKEN }}
upstreams:
  - name: openai
    kind: openai
    base_url: http://127.0.0.1:{provider_port}
    api_key: {{ env: FAKE_PROVIDER_KEY }}
recording:
  store_bodies: false
  checkpoint_every_secs: 1
sink:
  kind: none
"""
    )
    token = (
        subprocess.run(
            [
                str(gateway_bin),
                "token",
                "--config",
                str(gw_cfg),
                "--agent",
                "agents-app",
                "--name",
                "Agents SDK app",
                "--ttl",
                "3600",
            ],
            check=True,
            capture_output=True,
            env=env,
        )
        .stdout.decode()
        .strip()
    )

    # The connector reads these, as an application would.
    os.environ["UNDENIA_ENDPOINT"] = f"https://localhost:{tls_port}"
    os.environ["UNDENIA_TOKEN"] = token
    os.environ["UNDENIA_CA_FILE"] = str(cert)
    os.environ["OPENAI_AGENTS_DISABLE_TRACING"] = "0"

    with (
        serve(provider_port, expected_key=PROVIDER_KEY),
        process([str(gateway_bin), "serve", "--config", str(gw_cfg)], env, work / "gateway.log"),
    ):
        wait_http(f"http://127.0.0.1:{gw_port}/", log=work / "gateway.log")
        outcome = asyncio.run(run_agents(f"http://127.0.0.1:{gw_port}/openai/v1", token))
        print(json.dumps({k: v for k, v in outcome.items() if k != "stats"}))
        check(outcome["responses"] == ANSWER_TEXT, "handoff + tool run answers through the gateway")
        check(outcome["stream"] == ANSWER_TEXT, "streamed chat completions run answers")
        check(outcome["withheld"] == ANSWER_TEXT, "run without sensitive tracing data answers")
        check(outcome["failed"] == "BadRequestError", "provider error reaches the agent")
        check(outcome["guardrail"] == "triggered", "guardrail tripwire stops the run")
        check(outcome["flushed"] is True, "connector flushed every event")
        stats = outcome["stats"]
        check(stats["errors"] == 0 and stats["rejected"] == 0, "no connector error, no rejection")
        check(FAIL_MODEL in FakeOpenAIHandler.seen_models, "the provider saw the failing call")
        check(outcome["strict"] == ANSWER_TEXT, "strict mode, Undenia up: the run answers")
        check(outcome["strict_flushed"] is True, "strict mode: connector flushed every event")
        strict_stats = outcome["strict_stats"]
        check(
            strict_stats["strict_declared"] == 3 and strict_stats["strict_refused"] == 0,
            "strict mode: two model calls and one tool call declared before they ran",
        )
        check(outcome["strict_down"] == "refused", "strict mode, Undenia down: the run is refused")
        check(
            STRICT_DOWN_MODEL not in FakeOpenAIHandler.seen_models,
            "strict mode, Undenia down: no model call reached the provider",
        )
        if args.js:
            js = subprocess.run(
                ["node", str(HERE.parent / "js" / "e2e" / "agent.mjs")],
                env={
                    **os.environ,
                    "OPENAI_BASE_URL": f"http://127.0.0.1:{gw_port}/openai/v1",
                    "E2E_PROMPT": PROMPT_TEXT,
                    "E2E_RESULT": RESULT_TEXT,
                    "E2E_DOWN_ENDPOINT": f"https://localhost:{free_ports(1)[0]}",
                    "E2E_STRICT_DOWN_MODEL": JS_STRICT_DOWN_MODEL,
                },
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            print(js.stderr.strip()[-2000:])
            check(js.returncode == 0, "JavaScript agents ran")
            js_outcome = json.loads(js.stdout.strip().splitlines()[-1])
            check(js_outcome["output"] == ANSWER_TEXT, "JavaScript run answers through the gateway")
            check(
                js_outcome["flushed"] is True
                and js_outcome["errors"] == 0
                and js_outcome["rejected"] == 0,
                "JavaScript connector flushed every event without error",
            )
            check(
                js_outcome["strict"] == ANSWER_TEXT,
                "JavaScript strict mode, Undenia up: the run answers",
            )
            check(
                js_outcome["strictFlushed"] is True
                and js_outcome["strictDeclared"] == 3
                and js_outcome["strictRefused"] == 0
                and js_outcome["strictUnmatched"] == 0,
                "JavaScript strict mode: two model calls and one tool call declared first",
            )
            check(
                js_outcome["strictDown"] == "refused",
                "JavaScript strict mode, Undenia down: the run is refused",
            )
            check(
                JS_STRICT_DOWN_MODEL not in FakeOpenAIHandler.seen_models,
                "JavaScript strict mode, Undenia down: no model call reached the provider",
            )
        time.sleep(3)  # gateway checkpoint (1 s)

    export = work / "export.jsonl"
    with export.open("wb") as out:
        subprocess.run(
            [str(gateway_bin), "export", "--config", str(gw_cfg)], check=True, stdout=out, env=env
        )
    identity = json.loads(
        subprocess.run(
            [str(gateway_bin), "identity", "--config", str(gw_cfg)],
            check=True,
            capture_output=True,
            env=env,
        ).stdout
    )
    keys = work / "keys.json"
    keys.write_text(
        json.dumps(
            {
                "v": 2,
                "sensors": {
                    identity["sensor"]: [
                        {"key": identity["public_key"], "from_seq": 0, "until_seq": None}
                    ]
                },
            }
        )
    )
    rust = subprocess.run(
        [str(verify_bin), str(export), "--keys", str(keys)],
        capture_output=True,
        text=True,
        check=False,
    )
    print(rust.stdout.strip())
    check(rust.returncode == 0, "undenia-verify: intact")
    py = subprocess.run(
        [sys.executable, "-m", "undenia.cli", str(export), "--keys", str(keys)],
        capture_output=True,
        text=True,
        check=False,
    )
    print(py.stdout.strip())
    check(py.returncode == 0, "undenia-verify-py: intact")

    raw = export.read_bytes()
    must_not_leak = {
        "prompt": PROMPT_TEXT,
        "answer": ANSWER_TEXT,
        "tool arguments": TOOL_ARG_VALUE,
        "tool result": RESULT_TEXT,
        "provider key": PROVIDER_KEY,
        "gateway token": token,
        "word from the prompt": "payroll review",
        "name from the prompt": "erin",
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    events = [json.loads(line) for line in raw.splitlines()]
    events = [e for e in events if "kind" in e]
    declared = [e for e in events if e["data"].get("source") == "declared"]
    ours = [e for e in declared if e["data"].get("via", {}).get("name") == "openai-agents"]
    check(len(ours) > 0, "declared events from the connector are in the chain")
    check(
        all(e["agent"]["id"] == "agents-app" for e in ours),
        "events attributed to the application's gateway token",
    )

    def of(agent: str, kind: str | None = None) -> list[dict[str, Any]]:
        return [
            e
            for e in ours
            if e["data"].get("declared_agent_id") == agent and (kind is None or e["kind"] == kind)
        ]

    strict = of("Strict analyst")
    check(
        sorted(e["kind"] for e in strict)
        == sorted(["llm.request", "llm.response"] * 2 + ["mcp.call", "mcp.result"]),
        "strict mode: each model call and tool call recorded exactly once",
    )
    check(
        all(e["data"].get("declared_before_call") is True for e in strict),
        "strict mode: calls declared before they ran",
    )
    ids = [e["data"].get("request_id") or e["data"].get("call_id") for e in strict]
    check(all(ids.count(i) == 2 for i in ids), "strict mode: each response names its request")
    check(
        not [e for e in of("Strict down") if e["kind"] == "llm.request"],
        "strict mode, Undenia down: no model call declared",
    )
    check(len(of("Triage", "llm.request")) == 1, "Triage: one declared model call")
    analyst_calls = of("Payroll analyst", "llm.request")
    check(len(analyst_calls) == 2, "Payroll analyst: two declared model calls")
    check(
        analyst_calls[0]["data"].get("handoff_from") == "Triage",
        "the handoff rides on the analyst's first call",
    )
    tool = of("Payroll analyst", "mcp.call")
    check(
        len(tool) == 1
        and tool[0]["data"]["tool"] == "payroll_lookup"
        and tool[0]["data"]["server"] == "openai-agents:local",
        "function tool declared as mcp.call on openai-agents:local",
    )
    check(len(of("Payroll analyst", "mcp.result")) == 1, "function tool result declared")
    check(
        [e["data"]["api"] for e in of("Streamer", "llm.request")] == ["chat_completions"] * 2,
        "streamed chat completions declared",
    )
    quiet = of("Quiet")
    check(
        len(quiet) == 2 and all(e["data"].get("content_withheld") is True for e in quiet),
        "sensitive data off: content_withheld recorded",
    )
    failed = of("Failing", "llm.response")
    check(
        len(failed) == 1 and failed[0]["data"].get("error") == "Error getting response",
        "failed model call declared with the SDK's error label",
    )
    approvals = of("Guarded", "approval.decided")
    check(
        len(approvals) == 1
        and approvals[0]["data"]["decision"] == "denied"
        and approvals[0]["data"]["approver"] == "guardrail:block_all",
        "guardrail tripwire declared as a denied approval",
    )
    requests = [e for e in ours if e["kind"] == "llm.request"]
    replies = [e for e in ours if e["kind"] == "llm.response"]
    check(
        {e["data"]["request_id"] for e in requests} == {e["data"]["request_id"] for e in replies},
        "each declared request has its response",
    )
    if args.js:
        check(
            len(of("JS triage", "llm.request")) == 1, "JavaScript: Triage declared one model call"
        )
        js_calls = of("JS analyst", "llm.request")
        check(
            len(js_calls) == 2 and js_calls[0]["data"].get("handoff_from") == "JS triage",
            "JavaScript: the handoff rides on the analyst's first call",
        )
        js_tool = of("JS analyst", "mcp.call")
        check(
            len(js_tool) == 1 and js_tool[0]["data"]["tool"] == "payroll_lookup",
            "JavaScript: function tool declared",
        )
        check(
            of("JS triage", "llm.request")[0]["data"].get("guardrails") == ["js_polite"],
            "JavaScript: guardrail carried on the next event",
        )
        js_strict = of("JS strict analyst")
        check(
            sorted(e["kind"] for e in js_strict)
            == sorted(["llm.request", "llm.response"] * 2 + ["mcp.call", "mcp.result"]),
            "JavaScript strict mode: each model call and tool call recorded exactly once",
        )
        check(
            all(e["data"].get("declared_before_call") is True for e in js_strict),
            "JavaScript strict mode: calls declared before they ran",
        )
        js_ids = [e["data"].get("request_id") or e["data"].get("call_id") for e in js_strict]
        check(
            all(js_ids.count(i) == 2 for i in js_ids),
            "JavaScript strict mode: each response names its request",
        )
        check(not of("JS strict down"), "JavaScript strict mode, Undenia down: nothing declared")
    observed = [e for e in events if e["kind"].startswith("llm.") and e not in declared]
    check(
        len(observed) >= 2 * len(requests),
        "the gateway also recorded what left for the provider",
    )
    if not args.keep:
        for path in sorted(work.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        work.rmdir()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
