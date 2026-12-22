# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the LlamaIndex connector (#62).

Starts, on loopback only:

    fake OpenAI provider ◀── undenia-gateway ◀── LlamaIndex agent (OpenAI LLM + a tool)
                                   ▲                   │
                                   └─ TLS terminator ◀─┘ declared events (this connector)

A LlamaIndex ``FunctionAgent`` uses LlamaIndex's ``OpenAI`` LLM pointed at
``undenia-gateway`` (which records what really leaves for the provider) and
declares each LLM and tool call with this connector to the same gateway
(``POST /v1/declared``). It runs an agent with a tool call, a streamed
agent, a failing LLM call, and a call while Undenia is unreachable. At the
end the gateway journal is exported and checked with both verifiers, and
the script asserts that the declared events are there and that no prompt,
answer, tool argument, tool result or key leaked.

Usage (from integrations/llamaindex, after ``cargo build -p undenia-gateway -p undenia-verify``)::

    uv sync --all-groups
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_openai import FAILING_MODEL, TOOL_NAME, FakeOpenAI, free_port, serve

SYSTEM_TEXT = "SYSTEM-MARK-2201 you review supplier contracts"
PROMPT_TEXT = "PROMPT-MARK-7731 can acme terminate the supply contract"
ANSWER_TEXT = "ANSWER-MARK-4410"
TOOL_ARG = "clause-ARG-5521"
TOOL_RESULT = "RESULT-MARK-9930"
PROVIDER_KEY = "provider-key-TEST-0001"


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
        self.server = self.loop.run_until_complete(
            asyncio.start_server(self._handle, "127.0.0.1", self.tls_port, ssl=self.ctx)
        )
        self.loop.run_forever()

    def start(self) -> None:
        self.thread.start()


def wait_http(url: str, timeout: float = 60.0) -> None:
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


def run_agent(gw_port: int, endpoint: str, token: str, cert: Path, dead_port: int) -> None:
    """The application side: LlamaIndex agents recorded by the connector."""
    from llama_index.core.agent.workflow import FunctionAgent
    from llama_index.core.base.llms.types import ChatMessage
    from llama_index.core.tools import FunctionTool
    from llama_index.llms.openai import OpenAI

    from undenia_llamaindex import UndeniaRecorder, undenia_agent

    os.environ["UNDENIA_CA_FILE"] = str(cert)

    def lookup_clause(clause: str) -> str:
        """Look up the text of a contract clause."""
        return f"{TOOL_RESULT} for {clause}"

    def llm(model: str) -> OpenAI:
        return OpenAI(
            model=model,
            api_base=f"http://127.0.0.1:{gw_port}/openai/v1",
            api_key=token,  # the gateway token: the gateway swaps in the provider key
            max_retries=0,
        )

    def agent(streaming: bool) -> FunctionAgent:
        return FunctionAgent(
            name="contract_agent",
            description="Reviews supplier contracts.",
            tools=[FunctionTool.from_defaults(lookup_clause, name=TOOL_NAME)],
            llm=llm("gpt-4o-mini" if not streaming else "gpt-4o"),
            system_prompt=SYSTEM_TEXT,
            streaming=streaming,
        )

    recorder = UndeniaRecorder(endpoint, token=token, flush_interval=0.1).attach()

    async def scenarios() -> None:
        out = await agent(False).run(user_msg=PROMPT_TEXT)
        check(str(out) == ANSWER_TEXT, "agent answered through undenia-gateway")
        with undenia_agent("streaming-agent"):
            handler = agent(True).run(user_msg=PROMPT_TEXT)
            async for _ in handler.stream_events():
                pass
            streamed = await handler
        check(ANSWER_TEXT in str(streamed), "streamed agent answered")

    asyncio.run(scenarios())

    messages = [ChatMessage(role="user", content=PROMPT_TEXT)]
    try:
        llm(FAILING_MODEL).chat(messages)
        failed = False
    except Exception:
        failed = True
    check(failed, "provider error reaches the application")

    check(recorder.flush(10.0), "connector flushed its queue")
    stats = recorder.stats
    check(stats.errors == 0 and stats.rejected == 0, f"no connector error ({stats})")
    check(stats.unmatched_ends == 0, "every end matched its start")
    recorder.detach()
    recorder.close()

    # Undenia unreachable: the application is neither broken nor slowed.
    down = UndeniaRecorder(
        f"https://localhost:{dead_port}", token=token, max_retries=0, timeout=0.5
    ).attach()
    started = time.monotonic()
    answer = llm("gpt-4o-mini").chat(messages)
    elapsed = time.monotonic() - started
    check(answer.message.content == ANSWER_TEXT, "Undenia down: the call still succeeds")
    check(elapsed < 2.0, f"Undenia down: the call is not slowed ({elapsed:.2f} s)")
    down.flush(3.0)
    check(down.stats.dropped_after_retries == 2, "Undenia down: the loss is counted")
    down.detach()
    down.close(1.0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    work = Path(tempfile.mkdtemp(prefix="undenia-llamaindex-e2e-"))
    print(f"work directory: {work}")

    gw_port, admin_port, tls_port, dead_port = (free_port() for _ in range(4))
    _provider, provider_port = serve(ANSWER_TEXT, TOOL_ARG, PROVIDER_KEY)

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
                "llamaindex-app",
                "--name",
                "LlamaIndex application",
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

    with process([str(gateway_bin), "serve", "--config", str(gw_cfg)], env, work / "gateway.log"):
        wait_http(f"http://127.0.0.1:{gw_port}/")
        run_agent(gw_port, f"https://localhost:{tls_port}", token, cert, dead_port)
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
        "system prompt": SYSTEM_TEXT,
        "prompt": PROMPT_TEXT,
        "answer": ANSWER_TEXT,
        "tool argument": TOOL_ARG,
        "tool result": TOOL_RESULT,
        "provider key": PROVIDER_KEY,
        "gateway token": token,
        "word from the prompt": "terminate",
        "word from the system prompt": "supplier",
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    events = [json.loads(line) for line in raw.splitlines()]
    events = [e for e in events if "kind" in e]
    declared = [e for e in events if e["data"].get("source") == "declared"]
    ours = [e for e in declared if e["data"].get("via", {}).get("name") == "llamaindex"]
    check(bool(ours), "declared events carry via.name = llamaindex")
    check(
        all(e["agent"]["id"] == "llamaindex-app" for e in ours),
        "events attributed to the application's gateway token",
    )

    def of(model: str, kind: str) -> list[dict[str, Any]]:
        return [e for e in ours if e["kind"] == kind and e["data"].get("model") == model]

    reqs, resps = of("gpt-4o-mini", "llm.request"), of("gpt-4o-mini", "llm.response")
    check(len(reqs) == 2 and len(resps) == 2, "2 declared LLM calls in the tool-using agent")
    check(
        {e["data"]["request_id"] for e in reqs} == {e["data"]["request_id"] for e in resps},
        "each declared request has its response",
    )
    check(
        {e["data"].get("declared_agent_id") for e in reqs} == {"contract_agent"},
        "agent named after the LlamaIndex agent",
    )
    check(all(e["data"]["provider"] == "openai" for e in reqs), "provider from the LLM package")
    check(
        all(e["data"]["tokens_in"] == 11 and e["data"]["tokens_out"] == 3 for e in resps),
        "token usage declared",
    )
    calls = [e for e in ours if e["kind"] == "mcp.call"]
    results = [e for e in ours if e["kind"] == "mcp.result"]
    check(len(calls) == 2 and len(results) == 2, "tool calls declared (agent and streamed agent)")
    check(
        all(
            e["data"]["server"] == "llamaindex:local" and e["data"]["tool"] == TOOL_NAME
            for e in calls + results
        ),
        "local tool declared with server llamaindex:local",
    )
    check(
        all(str(e["data"].get("tool_call_id", "")).startswith("call_e2e_") for e in calls),
        "tool calls carry the model's tool call id",
    )
    stream_resps = of("gpt-4o", "llm.response")
    check(
        len(stream_resps) == 2 and all(e["data"].get("stream") is True for e in stream_resps),
        "streamed LLM calls declared as streamed",
    )
    check(
        {e["data"].get("declared_agent_id") for e in stream_resps} == {"streaming-agent"},
        "undenia_agent() names the agent",
    )
    failed = of(FAILING_MODEL, "llm.response")
    check(
        len(failed) == 1 and str(failed[0]["data"].get("error")) == "RateLimitError",
        "failed LLM call declared with its error class",
    )
    observed = [e for e in events if e["kind"].startswith("llm.") and e not in declared]
    check(len(observed) >= 10, "the gateway also recorded what left for the provider")
    observed_ids = {e["data"].get("upstream_response_id") for e in observed}
    check(
        any(e["data"].get("response_id") in observed_ids for e in resps),
        "declared response ids match the gateway's observed responses",
    )
    check(FakeOpenAI.seen_models.count(FAILING_MODEL) == 1, "the failing call reached the provider")
    if not args.keep:
        for path in sorted(work.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        work.rmdir()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
