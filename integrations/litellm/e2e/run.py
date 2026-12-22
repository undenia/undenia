# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the LiteLLM connector (#47).

Starts, on loopback only:

    fake OpenAI provider ◀── undenia-gateway ◀── LiteLLM proxy ◀── test client
                                   ▲                   │
                                   └─ TLS terminator ◀─┘ declared events (undenia-litellm)

The LiteLLM proxy sends model calls through ``undenia-gateway`` (which records
what really leaves for the provider) and declares each call with this
connector to the same gateway (``POST /v1/declared``). At the end the gateway
journal is exported and checked with both verifiers, and the script asserts
that the declared events are there and that no prompt, answer or key leaked.

Usage (from integrations/litellm, after ``cargo build -p undenia-gateway -p undenia-verify``)::

    uv sync
    uv pip install "litellm[proxy]==<the locked LiteLLM version>"
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug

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

PROMPT_TEXT = "PROMPT-MARK-7731 summarise the payroll of alice"
ANSWER_TEXT = "ANSWER-MARK-4410"
PROVIDER_KEY = "provider-key-TEST-0001"
END_USER = "customer-42"
MASTER_KEY = "sk-master-" + os.urandom(16).hex()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# Models the fake provider was actually asked for.
SEEN_MODELS: list[str] = []


class FakeOpenAI(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        SEEN_MODELS.append(str(request.get("model")))
        if self.headers.get("authorization") != f"Bearer {PROVIDER_KEY}":
            self._send(401, {"error": {"message": "bad key"}})
            return
        if request.get("model") == "always-fails":
            self._send(429, {"error": {"message": "rate limited", "type": "rate_limit"}})
            return
        self._send(
            200,
            {
                "id": "chatcmpl-e2e",
                "object": "chat.completion",
                "created": 1798000000,
                "model": request.get("model", "m"),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": ANSWER_TEXT},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14},
            },
        )

    def _send(self, status: int, body: dict[str, Any]) -> None:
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


def post(url: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"content-type": "application/json", "authorization": f"Bearer {MASTER_KEY}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, {}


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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    work = Path(tempfile.mkdtemp(prefix="undenia-litellm-e2e-"))
    print(f"work directory: {work}")

    provider_port, gw_port, admin_port, tls_port, proxy_port = (free_port() for _ in range(5))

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
                "litellm-proxy",
                "--name",
                "LiteLLM proxy",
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

    proxy_cfg = work / "litellm.yaml"
    proxy_cfg.write_text(
        f"""model_list:
  - model_name: gpt-test
    litellm_params:
      model: openai/gpt-test
      api_base: http://127.0.0.1:{gw_port}/openai/v1
      api_key: os.environ/UNDENIA_GATEWAY_AGENT_TOKEN
  - model_name: gpt-strict
    litellm_params:
      model: openai/gpt-strict
      api_base: http://127.0.0.1:{gw_port}/openai/v1
      api_key: os.environ/UNDENIA_GATEWAY_AGENT_TOKEN
  - model_name: gpt-strict-down
    litellm_params:
      model: openai/gpt-strict-down
      api_base: http://127.0.0.1:{gw_port}/openai/v1
      api_key: os.environ/UNDENIA_GATEWAY_AGENT_TOKEN
  - model_name: always-fails
    litellm_params:
      model: openai/always-fails
      api_base: http://127.0.0.1:{gw_port}/openai/v1
      api_key: os.environ/UNDENIA_GATEWAY_AGENT_TOKEN
      num_retries: 0
litellm_settings:
  callbacks: undenia_litellm.proxy_handler_instance
"""
    )
    proxy_env = {
        **os.environ,
        "UNDENIA_GATEWAY_AGENT_TOKEN": token,
        "UNDENIA_ENDPOINT": f"https://localhost:{tls_port}",
        "UNDENIA_TOKEN": token,
        "UNDENIA_CA_FILE": str(cert),
        "UNDENIA_LITELLM_DEFAULT_AGENT": "litellm-e2e",
        "LITELLM_MASTER_KEY": MASTER_KEY,
    }
    strict_port, strict_down_port, dead_port = free_port(), free_port(), free_port()
    strict_env = {**proxy_env, "UNDENIA_LITELLM_STRICT": "true"}
    # Nothing listens on dead_port: Undenia is "down" for this proxy.
    strict_down_env = {**strict_env, "UNDENIA_ENDPOINT": f"https://localhost:{dead_port}"}

    def litellm_proxy(port: int, environ: dict[str, str], log: str) -> Any:
        cmd = [str(Path(sys.executable).with_name("litellm")), "--config", str(proxy_cfg)]
        return process([*cmd, "--host", "127.0.0.1", "--port", str(port)], environ, work / log)

    with (
        process([str(gateway_bin), "serve", "--config", str(gw_cfg)], env, work / "gateway.log"),
        litellm_proxy(proxy_port, proxy_env, "litellm.log") as proxy,
        litellm_proxy(strict_port, strict_env, "litellm-strict.log") as strict_proxy,
        litellm_proxy(strict_down_port, strict_down_env, "litellm-strict-down.log") as down_proxy,
    ):
        wait_http(f"http://127.0.0.1:{gw_port}/")
        wait_http(f"http://127.0.0.1:{proxy_port}/health/liveliness", timeout=120)
        base = f"http://127.0.0.1:{proxy_port}"
        for _ in range(3):
            status, body = post(
                f"{base}/v1/chat/completions",
                {
                    "model": "gpt-test",
                    "user": END_USER,
                    "messages": [{"role": "user", "content": PROMPT_TEXT}],
                },
            )
            check(status == 200, "LiteLLM proxy answers through undenia-gateway")
            check(body["choices"][0]["message"]["content"] == ANSWER_TEXT, "answer passed through")
        status, _ = post(
            f"{base}/v1/chat/completions",
            {"model": "always-fails", "messages": [{"role": "user", "content": PROMPT_TEXT}]},
        )
        check(status == 429, "provider error is returned by the proxy")

        wait_http(f"http://127.0.0.1:{strict_port}/health/liveliness", timeout=120)
        wait_http(f"http://127.0.0.1:{strict_down_port}/health/liveliness", timeout=120)
        status, body = post(
            f"http://127.0.0.1:{strict_port}/v1/chat/completions",
            {"model": "gpt-strict", "messages": [{"role": "user", "content": PROMPT_TEXT}]},
        )
        check(status == 200, "strict mode: the call goes through when Undenia accepts it")
        status, _ = post(
            f"http://127.0.0.1:{strict_down_port}/v1/chat/completions",
            {"model": "gpt-strict-down", "messages": [{"role": "user", "content": PROMPT_TEXT}]},
        )
        check(status == 503, "strict mode: the call is refused when Undenia is down")

        time.sleep(4)  # connector flush (0.5 s) and gateway checkpoint (1 s)
        for p in (proxy, strict_proxy, down_proxy):
            p.terminate()
        for p in (proxy, strict_proxy, down_proxy):
            p.wait(timeout=20)
        time.sleep(2)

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
        "provider key": PROVIDER_KEY,
        "LiteLLM master key": MASTER_KEY,
        "gateway token": token,
        "word from the prompt": "payroll",
        "name from the prompt": "alice",
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    events = [json.loads(line) for line in raw.splitlines() if b'"type"' not in line[:20]]
    events = [e for e in events if "kind" in e]
    declared = [e for e in events if e["data"].get("source") == "declared"]
    litellm_events = [e for e in declared if e["data"].get("via", {}).get("name") == "litellm"]

    def model(e: dict[str, Any]) -> str:
        return str(e["data"].get("model", "")).split("/")[-1]

    normal = [e for e in litellm_events if model(e) in {"gpt-test", "always-fails"}]
    requests = [e for e in normal if e["kind"] == "llm.request"]
    responses = [e for e in normal if e["kind"] == "llm.response"]
    check(len(requests) == 4 and len(responses) == 4, "4 declared request/response pairs")
    check(
        {e["data"]["request_id"] for e in requests} == {e["data"]["request_id"] for e in responses},
        "each declared request has its response",
    )
    check(
        sum(1 for e in requests if e["data"].get("declared_agent_id") == END_USER) == 3,
        "agent named after the request's end user",
    )
    check(
        all(e["agent"]["id"] == "litellm-proxy" for e in litellm_events),
        "events attributed to the proxy's gateway token",
    )
    failed = [e for e in responses if e["data"].get("error")]
    check(
        len(failed) == 1 and failed[0]["data"].get("error_code") == "429",
        "failure declared with its code",
    )
    observed = [e for e in events if e["kind"].startswith("llm.") and e not in declared]
    check(len(observed) >= 6, "the gateway also recorded what left for the provider")

    strict = [e for e in litellm_events if model(e) == "gpt-strict"]
    check(
        [e["kind"] for e in strict] == ["llm.request", "llm.response"],
        "strict mode: one request declared before the call, one response after",
    )
    check(strict[0]["data"].get("declared_before_call") is True, "strict request marked as such")
    check(
        strict[0]["data"]["request_id"] == strict[1]["data"]["request_id"],
        "strict request and response share LiteLLM's call id",
    )
    check(
        "gpt-strict" in SEEN_MODELS and "gpt-strict-down" not in SEEN_MODELS,
        "strict mode: the refused call never reached the provider",
    )
    if not args.keep:
        for path in sorted(work.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        work.rmdir()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
