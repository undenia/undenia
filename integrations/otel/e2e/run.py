# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the OTLP receiver of undenia-gateway (#51).

Starts, on loopback only:

    fake OpenAI provider ◀── undenia-gateway (/openai) ◀── app.py (OpenAI SDK)
                                   ▲
                                   └── POST /v1/otlp/traces ◀── app.py (OTLP/HTTP exporter)

``app.py`` is a small agent instrumented with the OpenTelemetry SDK and the
``opentelemetry-instrumentation-openai-v2`` instrumentation. Its model calls
go through the gateway's LLM proxy (observed events) and its spans go to the
gateway's OTLP receiver (declared events). It runs twice: once with the
latest GenAI semantic conventions and content capture on the spans, once with
the instrumentation's default (semconv 1.30, no content on spans).

At the end the gateway journal is exported and checked with both verifiers,
and the script asserts the declared events, their hashes and that no prompt,
answer, tool argument, result or key leaked. It also checks that the app is
not slowed or broken when the gateway is down or refuses its token.

Usage (from integrations/otel, after ``cargo build -p undenia-gateway -p undenia-verify``)::

    uv sync --locked
    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug

Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.metadata
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import app
import fake_provider
from undenia.client import content_sha256

PROVIDER_KEY = "provider-key-TEST-" + os.urandom(6).hex()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_http(url: str, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(url, timeout=2).read()
        except urllib.error.HTTPError:
            return
        except OSError:
            time.sleep(0.3)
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


def run_app(env: dict[str, str], log: Path) -> tuple[int, float]:
    """Run app.py; returns its exit code and wall time."""
    started = time.monotonic()
    with log.open("wb") as out:
        code = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("app.py"))],
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
            timeout=120,
            check=False,
        ).returncode
    return code, time.monotonic() - started


def instrumentation_version() -> tuple[int, int]:
    """Major and minor version of opentelemetry-instrumentation-openai-v2."""
    version = importlib.metadata.version("opentelemetry-instrumentation-openai-v2")
    print(f"     opentelemetry-instrumentation-openai-v2 {version}")
    major, minor = (re.match(r"\d+", part) for part in version.split(".")[:2])
    return int(major.group() if major else 0), int(minor.group() if minor else 0)


def tool_hash(name: str, value: str) -> str:
    """The receiver's documented hash of one content attribute."""
    return content_sha256({"attributes": {name: value}, "events": []})


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    work = Path(tempfile.mkdtemp(prefix="undenia-otel-e2e-"))
    print(f"work directory: {work}")

    provider_port, gw_port, admin_port, dead_port = (free_port() for _ in range(4))
    fake_provider.start(provider_port, PROVIDER_KEY)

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
                "invoice-app",
                "--name",
                "Invoice app",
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

    def app_env(service: str, endpoint: str, bearer: str, latest: bool) -> dict[str, str]:
        e = {
            **os.environ,
            "E2E_SERVICE": service,
            "OPENAI_BASE_URL": f"http://127.0.0.1:{gw_port}/openai/v1",
            "OPENAI_API_KEY": token,
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": endpoint,
            "OTEL_EXPORTER_OTLP_TRACES_HEADERS": f"Authorization=Bearer%20{bearer}",
            "OTEL_EXPORTER_OTLP_TRACES_COMPRESSION": "gzip",
            "OTEL_LOGS_EXPORTER": "none",
            "OTEL_METRICS_EXPORTER": "none",
        }
        if latest:
            e["OTEL_SEMCONV_STABILITY_OPT_IN"] = "gen_ai_latest_experimental"
            e["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "span_only"
        else:
            e["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "true"
        return e

    otlp = f"http://127.0.0.1:{gw_port}/v1/otlp/traces"
    with process([str(gateway_bin), "serve", "--config", str(gw_cfg)], env, work / "gateway.log"):
        wait_http(f"http://127.0.0.1:{gw_port}/healthz")
        code, _ = run_app(app_env("invoice-app-latest", otlp, token, True), work / "app-latest.log")
        check(code == 0, "app (latest GenAI conventions) runs through the gateway")
        code, _ = run_app(
            app_env("invoice-app-legacy", otlp, token, False), work / "app-legacy.log"
        )
        check(code == 0, "app (default conventions) runs through the gateway")
        code, secs = run_app(
            app_env("invoice-app-badtoken", otlp, "not-a-token", True), work / "app-bad.log"
        )
        check(code == 0, "app still works when the gateway refuses its token")
        dead = f"http://127.0.0.1:{dead_port}/v1/otlp/traces"
        code, secs = run_app(app_env("invoice-app-down", dead, token, True), work / "app-down.log")
        print(f"     app run with the receiver down: {secs:.1f} s")
        check(code == 0, "app still works when the receiver is down")
        check(secs < 30, "app is not held by an unreachable receiver (bounded exporter timeout)")
        time.sleep(2.5)  # gateway checkpoint (1 s)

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
        "prompt": app.PROMPT_TEXT,
        "streamed prompt": app.STREAM_PROMPT,
        "embedded text": app.EMBED_TEXT,
        "answer": fake_provider.ANSWER_TEXT,
        "tool arguments": "ARGS-MARK-9034",
        "tool result": "RESULT-MARK-9035",
        "tool error message": "TOOL-ERROR-MARK-9036",
        "name from the prompt": "alice",
        "provider key": PROVIDER_KEY,
        "gateway token": token,
    }
    for label, value in must_not_leak.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    events = [json.loads(line) for line in raw.splitlines()]
    events = [e for e in events if "kind" in e]
    declared = [e for e in events if e["data"].get("source") == "declared"]

    def of(service: str) -> list[dict[str, Any]]:
        return [e for e in declared if e["data"].get("via", {}).get("name") == service]

    for service in ("invoice-app-latest", "invoice-app-legacy"):
        mine = of(service)
        kinds = sorted(e["kind"] for e in mine)
        check(
            kinds.count("llm.request") == 4 and kinds.count("llm.response") == 4,
            f"{service}: 4 model calls declared (chat, stream, failed, embeddings)",
        )
        check(
            kinds.count("mcp.call") == 2 and kinds.count("mcp.result") == 2,
            f"{service}: 2 tool calls declared",
        )
        check(
            all(e["agent"]["id"] == "invoice-app" for e in mine),
            f"{service}: attributed to the gateway token's agent",
        )
        check(
            all(e["data"].get("declared_agent_id") == app.AGENT_ID for e in mine),
            f"{service}: the invoke_agent span names the agent of its children",
        )
        check(
            all(e["data"]["via"].get("version") == "1.0.0" for e in mine),
            f"{service}: via carries service.version",
        )
        check(
            all(e["data"].get("convention") == "gen_ai" for e in mine),
            f"{service}: read with the GenAI table",
        )
        responses = [e for e in mine if e["kind"] == "llm.response"]
        ops = sorted(e["data"]["operation"] for e in responses)
        check(ops == ["chat", "chat", "chat", "embeddings"], f"{service}: operations {ops}")
        failed = [e for e in responses if e["data"].get("error")]
        check(len(failed) == 1, f"{service}: the failed model call carries an error")
        ok = [
            e for e in responses if not e["data"].get("error") and e["data"]["operation"] == "chat"
        ]
        check(
            sorted(e["data"]["tokens_out"] for e in ok) == [3, 5],
            f"{service}: tokens of the plain and streamed answers",
        )
        check(
            all(e["data"]["provider"] == "openai" for e in responses),
            f"{service}: provider recorded",
        )
        calls = {e["data"]["tool"]: e for e in mine if e["kind"] == "mcp.call"}
        results = {e["data"]["tool"]: e for e in mine if e["kind"] == "mcp.result"}
        check(set(calls) == {"lookup_invoice", "charge_card"}, f"{service}: tool names")
        check(
            calls["lookup_invoice"]["data"]["args_sha256"]
            == tool_hash("gen_ai.tool.call.arguments", app.TOOL_ARGS),
            f"{service}: args_sha256 matches the documented hash of the arguments",
        )
        check(
            results["lookup_invoice"]["data"]["result_sha256"]
            == tool_hash("gen_ai.tool.call.result", app.TOOL_RESULT),
            f"{service}: result_sha256 matches the documented hash of the result",
        )
        check(
            calls["lookup_invoice"]["data"]["server"] == f"{service}:local"
            and calls["lookup_invoice"]["data"]["call_id"] == "call_e2e_1",
            f"{service}: server and call id",
        )
        charge = results["charge_card"]["data"]
        check(
            charge.get("error") == "TimeoutError" and charge.get("result_missing") is True,
            f"{service}: the failed tool call carries its error type, no result",
        )
        check(
            charge.get("error_message_sha256") == content_sha256(app.TOOL_ERROR.encode()),
            f"{service}: the error message is only hashed",
        )
        trace_ids = {e["data"]["trace_id"] for e in mine}
        check(len(trace_ids) == 1, f"{service}: one trace id kept for correlation")

    latest_req = [e for e in of("invoice-app-latest") if e["kind"] == "llm.request"]
    if instrumentation_version() < (2, 4):
        print(
            "note content on spans and the latest conventions need openai-v2 2.4b0 or later;"
            " skipped"
        )
        latest_req = []
    check(
        all(
            "body_missing" not in e["data"] for e in latest_req if e["data"]["operation"] == "chat"
        ),
        "latest conventions: prompts captured on spans are hashed into body_sha256",
    )
    check(
        not latest_req or {e["data"].get("semconv") for e in latest_req} == {"1.37.0", "1.30.0"},
        "semconv version read from each scope's schema URL",
    )
    legacy_req = [e for e in of("invoice-app-legacy") if e["kind"] == "llm.request"]
    check(
        all(e["data"].get("body_missing") is True for e in legacy_req),
        "default conventions: no content on spans, body_missing set",
    )
    check(
        not of("invoice-app-badtoken") and not of("invoice-app-down"),
        "nothing recorded from the refused and unreachable runs",
    )
    observed = [
        e for e in events if e["kind"] == "llm.request" and e["data"].get("source") != "declared"
    ]
    check(len(observed) >= 8, "the gateway also recorded the model calls it proxied")

    if not args.keep:
        for path in sorted(work.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        work.rmdir()
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
