# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the LangChain / LangGraph connector (#53).

Starts, on loopback only:

    fake OpenAI provider ◀── undenia-gateway ◀── LangGraph agent (ChatOpenAI + a tool)
                                   ▲                   │
                                   └─ TLS terminator ◀─┘ declared events (langchain-undenia)

A LangGraph ReAct-style graph uses ``ChatOpenAI`` pointed at
``undenia-gateway`` (which records what really leaves for the provider) and
declares each model and tool call with this connector to the same gateway
(``POST /v1/declared``). It runs a graph with a tool call, a streamed run,
a failing model call and strict mode against a dead endpoint. At the end the
gateway journal is exported and checked with both verifiers, and the script
asserts that the declared events are there and that no prompt, answer, tool
argument, tool result or key leaked.

Usage (from integrations/langchain, after ``cargo build -p undenia-gateway -p undenia-verify``)::

    uv sync --all-groups
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug

With ``--js``, the same checks also run on a LangGraph.js agent recorded by
``@undenia/langchain`` (``js/e2e/agent.mjs``; build the SDK and the package first).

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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

PROMPT_TEXT = "PROMPT-MARK-7731 what is the payroll of alice"
ANSWER_TEXT = "ANSWER-MARK-4410"
TOOL_ARG = "employee-ARG-5521"
TOOL_RESULT = "RESULT-MARK-9930"
PROVIDER_KEY = "provider-key-TEST-0001"
THREAD_ID = "thread-of-alice"

# Models the fake provider was actually asked for.
SEEN_MODELS: list[str] = []


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class FakeOpenAI(BaseHTTPRequestHandler):
    """Chat completions: asks for the tool first, answers once the tool result is there."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        model = str(request.get("model"))
        SEEN_MODELS.append(model)
        if self.headers.get("authorization") != f"Bearer {PROVIDER_KEY}":
            self._json(401, {"error": {"message": "bad key"}})
            return
        if model == "always-fails":
            self._json(429, {"error": {"message": "rate limited", "type": "rate_limit"}})
            return
        has_tool_result = any(m.get("role") == "tool" for m in request.get("messages", []))
        wants_tool = bool(request.get("tools")) and not has_tool_result
        message: dict[str, Any] = {"role": "assistant", "content": ANSWER_TEXT}
        finish = "stop"
        if wants_tool:
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_e2e_1",
                        "type": "function",
                        "function": {
                            "name": "lookup_salary",
                            "arguments": json.dumps({"employee": TOOL_ARG}),
                        },
                    }
                ],
            }
            finish = "tool_calls"
        usage = {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14}
        if request.get("stream"):
            self._stream(model, message, finish, usage)
            return
        self._json(
            200,
            {
                "id": f"chatcmpl-e2e-{len(SEEN_MODELS)}",
                "object": "chat.completion",
                "created": 1798000000,
                "model": model,
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": usage,
            },
        )

    def _stream(
        self, model: str, message: dict[str, Any], finish: str, usage: dict[str, int]
    ) -> None:
        base = {
            "id": f"chatcmpl-e2e-{len(SEEN_MODELS)}",
            "object": "chat.completion.chunk",
            "created": 1798000000,
            "model": model,
        }
        chunks: list[dict[str, Any]] = [
            {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]}
        ]
        if message.get("tool_calls"):
            call = message["tool_calls"][0]
            chunks.append(
                {**base, "choices": [{"index": 0, "delta": {"tool_calls": [{**call, "index": 0}]}}]}
            )
        else:
            text = str(message["content"])
            for part in (text[: len(text) // 2], text[len(text) // 2 :]):
                chunks.append({**base, "choices": [{"index": 0, "delta": {"content": part}}]})
        chunks.append({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
        chunks.append({**base, "choices": [], "usage": usage})
        body = b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks)
        body += b"data: [DONE]\n\n"
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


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
    """The application side: a LangGraph agent recorded by the connector."""
    from langchain_core.messages import BaseMessage, HumanMessage
    from langchain_core.tools import tool
    from langchain_openai import ChatOpenAI
    from langgraph.graph import START, MessagesState, StateGraph
    from langgraph.prebuilt import ToolNode, tools_condition

    from langchain_undenia import (
        UndeniaCallbackHandler,
        UndeniaUnavailableError,
        undenia_config,
    )

    os.environ["UNDENIA_CA_FILE"] = str(cert)

    @tool
    def lookup_salary(employee: str) -> str:
        """Look up the salary of an employee."""
        return f"{TOOL_RESULT} for {employee}"

    def model(name: str, **kwargs: Any) -> ChatOpenAI:
        return ChatOpenAI(
            model=name,
            base_url=f"http://127.0.0.1:{gw_port}/openai/v1",
            api_key=token,  # the gateway token: the gateway swaps in the provider key
            max_retries=0,
            **kwargs,
        )

    def graph(llm: ChatOpenAI, name: str) -> Any:
        bound = llm.bind_tools([lookup_salary])

        def call_model(state: MessagesState) -> dict[str, list[BaseMessage]]:
            return {"messages": [bound.invoke(state["messages"])]}

        builder = StateGraph(MessagesState)
        builder.add_node("agent", call_model)
        builder.add_node("tools", ToolNode([lookup_salary]))
        builder.add_edge(START, "agent")
        builder.add_conditional_edges("agent", tools_condition)
        builder.add_edge("tools", "agent")
        return builder.compile(name=name)

    handler = UndeniaCallbackHandler(endpoint, token=token, flush_interval=0.1)
    inputs = {"messages": [HumanMessage(PROMPT_TEXT)]}

    out = graph(model("gpt-test"), "hr-agent").invoke(
        inputs,
        config={"callbacks": [handler], "configurable": {"thread_id": THREAD_ID}},
    )
    check(out["messages"][-1].content == ANSWER_TEXT, "graph answered through undenia-gateway")

    streamed = ""
    for chunk, _meta in graph(model("gpt-stream", streaming=True), "hr-agent-stream").stream(
        inputs, config=undenia_config("streaming-agent", handler=handler), stream_mode="messages"
    ):
        if getattr(chunk, "type", "") == "AIMessageChunk":
            streamed += str(chunk.content)
    check(ANSWER_TEXT in streamed, "streamed graph answered")

    try:
        model("always-fails").invoke(PROMPT_TEXT, config={"callbacks": [handler]})
        failed = False
    except Exception:
        failed = True
    check(failed, "provider error reaches the application")

    strict = UndeniaCallbackHandler(
        f"https://localhost:{dead_port}", token=token, strict=True, max_retries=0
    )
    try:
        model("gpt-strict-down").invoke(PROMPT_TEXT, config={"callbacks": [strict]})
        refused = False
    except UndeniaUnavailableError:
        refused = True
    check(refused, "strict mode: the call is refused when Undenia is down")

    check(handler.flush(10.0), "connector flushed its queue")
    stats = handler.stats
    check(stats.errors == 0 and stats.rejected == 0, f"no connector error ({stats})")
    handler.close()


def run_js_agent(gw_port: int, endpoint: str, token: str, cert: Path) -> None:
    """The LangGraph.js agent (js/e2e/agent.mjs), recorded by @undenia/langchain."""
    agent = Path(__file__).resolve().parents[1] / "js" / "e2e" / "agent.mjs"
    env = {
        **os.environ,
        "GATEWAY_URL": f"http://127.0.0.1:{gw_port}",
        "UNDENIA_ENDPOINT": endpoint,
        "UNDENIA_TOKEN": token,
        "UNDENIA_CA_FILE": str(cert),
        "PROMPT_TEXT": PROMPT_TEXT,
        "ANSWER_TEXT": ANSWER_TEXT,
        "TOOL_RESULT": TOOL_RESULT,
        "THREAD_ID": THREAD_ID,
    }
    out = subprocess.run(
        ["node", str(agent)], env=env, capture_output=True, text=True, timeout=120, check=False
    )
    print(out.stdout.strip())
    if out.returncode != 0:
        print(out.stderr)
    check(out.returncode == 0, "LangGraph.js agent ran and its connector reported no error")


def check_js(ours: list[dict[str, Any]], seen: list[str]) -> None:
    js = [e for e in ours if e["data"].get("sdk", {}).get("name") == "undenia-typescript"]
    reqs = [e for e in js if e["kind"] == "llm.request" and e["data"]["model"] == "gpt-js"]
    resps = [e for e in js if e["kind"] == "llm.response" and e["data"]["model"] == "gpt-js"]
    check(len(reqs) == 2 and len(resps) == 2, "JS: 2 declared model calls in the graph")
    check(
        {e["data"].get("declared_agent_id") for e in reqs} == {"js-agent"},
        "JS: agent named after the LangGraph.js graph",
    )
    calls = [e for e in js if e["kind"] == "mcp.call"]
    check(
        len(calls) == 2 and all(e["data"]["server"] == "langchain:local" for e in calls),
        "JS: tool calls declared",
    )
    streamed = [
        e for e in js if e["kind"] == "llm.response" and e["data"]["model"] == "gpt-js-stream"
    ]
    check(
        len(streamed) == 2
        and {e["data"].get("declared_agent_id") for e in streamed} == {"js-streaming-agent"},
        "JS: streamed graph declared with undeniaConfig()'s agent",
    )
    failed = [e for e in js if e["kind"] == "llm.response" and e["data"]["model"] == "always-fails"]
    check(len(failed) == 1 and failed[0]["data"].get("error"), "JS: failed call declared")
    check("gpt-js" in seen, "JS: calls went through the gateway")
    strict = [e for e in js if e["kind"] == "llm.request" and e["data"]["model"] == "gpt-js-strict"]
    check(
        len(strict) == 1 and strict[0]["data"].get("declared_before_call") is True,
        "JS strict mode: the declaration was accepted by the gateway before the call",
    )
    check(
        "gpt-js-strict-down" not in seen,
        "JS strict mode: with Undenia down the call never reached the provider",
    )
    py = [e for e in ours if e["data"].get("sdk", {}).get("name") == "undenia-python"]
    same_prompt = {e["data"]["body_sha256"] for e in py if e["kind"] == "llm.request"} & {
        e["data"]["body_sha256"] for e in js if e["kind"] == "llm.request"
    }
    check(bool(same_prompt), "JS and Python hash the same conversation the same way")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    parser.add_argument("--js", action="store_true", help="also run the LangGraph.js agent")
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    work = Path(tempfile.mkdtemp(prefix="undenia-langchain-e2e-"))
    print(f"work directory: {work}")

    provider_port, gw_port, admin_port, tls_port, dead_port = (free_port() for _ in range(5))

    provider = ThreadingHTTPServer(("127.0.0.1", provider_port), FakeOpenAI)
    threading.Thread(target=provider.serve_forever, daemon=True).start()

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
                "langchain-app",
                "--name",
                "LangChain application",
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
        if args.js:
            run_js_agent(gw_port, f"https://localhost:{tls_port}", token, cert)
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
        "tool argument": TOOL_ARG,
        "tool result": TOOL_RESULT,
        "provider key": PROVIDER_KEY,
        "gateway token": token,
        "thread id": THREAD_ID,
        "word from the prompt": "payroll",
        "name from the prompt": "alice",
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    events = [json.loads(line) for line in raw.splitlines()]
    events = [e for e in events if "kind" in e]
    declared = [e for e in events if e["data"].get("source") == "declared"]
    every = [e for e in declared if e["data"].get("via", {}).get("name") == "langchain"]
    check(
        all(e["agent"]["id"] == "langchain-app" for e in every),
        "events attributed to the application's gateway token",
    )
    # The Python agent's events (the JS agent's are checked by check_js).
    ours = [e for e in every if e["data"].get("sdk", {}).get("name") == "undenia-python"]

    def of(model: str, kind: str) -> list[dict[str, Any]]:
        return [e for e in ours if e["kind"] == kind and e["data"].get("model") == model]

    reqs, resps = of("gpt-test", "llm.request"), of("gpt-test", "llm.response")
    check(len(reqs) == 2 and len(resps) == 2, "2 declared model calls in the tool-using graph")
    check(
        {e["data"]["request_id"] for e in reqs} == {e["data"]["request_id"] for e in resps},
        "each declared request has its response",
    )
    check(
        {e["data"].get("declared_agent_id") for e in reqs} == {"hr-agent"},
        "agent named after the LangGraph graph",
    )
    check(all(e["data"]["provider"] == "openai" for e in reqs), "provider from ls_provider")
    check(
        all(e["data"]["tokens_in"] == 11 and e["data"]["tokens_out"] == 3 for e in resps),
        "token usage declared",
    )
    calls = [e for e in ours if e["kind"] == "mcp.call"]
    results = [e for e in ours if e["kind"] == "mcp.result"]
    check(len(calls) == 2 and len(results) == 2, "tool calls declared (graph and streamed graph)")
    check(
        all(
            e["data"]["server"] == "langchain:local" and e["data"]["tool"] == "lookup_salary"
            for e in calls + results
        ),
        "local tool declared with server langchain:local",
    )
    check(
        {e["data"].get("langgraph_node") for e in calls} == {"tools"},
        "tool calls carry their LangGraph node",
    )
    stream_resps = of("gpt-stream", "llm.response")
    check(
        len(stream_resps) == 2 and all(e["data"].get("stream") is True for e in stream_resps),
        "streamed model calls declared as streamed",
    )
    check(
        {e["data"].get("declared_agent_id") for e in stream_resps} == {"streaming-agent"},
        "undenia_config() names the agent",
    )
    failed = of("always-fails", "llm.response")
    check(
        len(failed) == 1 and str(failed[0]["data"].get("error")).endswith("RateLimitError"),
        "failed model call declared with its error class",
    )
    check(not of("gpt-strict-down", "llm.request"), "strict refusal: nothing declared")
    check("gpt-strict-down" not in SEEN_MODELS, "strict mode: the refused call never left")
    observed = [e for e in events if e["kind"].startswith("llm.") and e not in declared]
    check(len(observed) >= 10, "the gateway also recorded what left for the provider")
    observed_ids = {e["data"].get("upstream_response_id") for e in observed}
    check(
        any(e["data"].get("response_id") in observed_ids for e in resps),
        "declared response ids match the gateway's observed responses",
    )
    if args.js:
        check_js(every, SEEN_MODELS)
    if not args.keep:
        for path in sorted(work.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        work.rmdir()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
