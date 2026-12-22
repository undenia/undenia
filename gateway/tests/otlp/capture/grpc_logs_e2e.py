# SPDX-License-Identifier: Apache-2.0
"""End-to-end check of the OTLP/gRPC listener and of OTLP logs (#112).

Starts, on loopback only, ``undenia-gateway`` with ``otlp.grpc_listen`` and
the fake provider of this folder, then runs ``apps/openai_v2_logs_app.py``
(OpenTelemetry Python SDK, official OTLP exporters,
``opentelemetry-instrumentation-openai-v2`` with its default conventions:
prompts and completions are **log events**) twice with the same content:

- over **OTLP/gRPC** (``OTEL_EXPORTER_OTLP_PROTOCOL=grpc``, gzip) to the
  gRPC listener, with one gateway token;
- over **OTLP/HTTP** (``http/protobuf``) to ``/v1/otlp/traces`` and
  ``/v1/otlp/logs``, with another token.

Then it exports the journal, verifies it with ``undenia-verify`` and
``undenia-verify-py``, and checks that both runs gave the same evidence,
that every model call carries the hash of its log events (recomputed from
the documented form for the prompts and the tool arguments), that nothing
of the content leaked, and that the app is neither broken nor held when
the gRPC listener refuses its token or is unreachable.

Usage (from this folder, after ``cargo build -p undenia-gateway -p undenia-verify``)::

    uv sync --locked
    uv run --no-sync python grpc_logs_e2e.py --bin-dir ../../../../target/debug
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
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

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "apps"))

# The app's content, imported without running it (it only runs under main).
import openai_v2_logs_app as app
from undenia.client import content_sha256

import fake_provider

# Members that differ between two runs of the same app: identifiers and
# times of the spans, and the fake provider's answer ids (it numbers them).
VOLATILE = {
    "trace_id",
    "span_id",
    "parent_span_id",
    "request_id",
    "started_at",
    "ended_at",
    "response_id",
}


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
def process(args: list[str], env: dict[str, str], log: Path) -> Iterator[None]:
    with log.open("wb") as out:
        proc = subprocess.Popen(args, env=env, stdout=out, stderr=subprocess.STDOUT)
        try:
            yield
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()


def run_app(env: dict[str, str], log: Path) -> tuple[int, float]:
    started = time.monotonic()
    with log.open("wb") as out:
        code = subprocess.run(
            [sys.executable, str(HERE / "apps" / "openai_v2_logs_app.py")],
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
            timeout=180,
            check=False,
        ).returncode
    return code, time.monotonic() - started


def record_digest(name: str, attributes: dict[str, Any], body: Any) -> str:
    """The documented digest of one GenAI log record."""
    return content_sha256({"name": name, "attributes": attributes, "body": body})


def folded(span_hash: str | None, digests: list[str]) -> str:
    """The documented hash of a span's content folded with its log records."""
    return content_sha256({"span": span_hash, "logs": digests})


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    work = Path(tempfile.mkdtemp(prefix="undenia-otlp-grpc-"))
    print(f"work directory: {work}")
    provider_port, gw_port, admin_port, grpc_port, dead_port = (free_port() for _ in range(5))
    fake_provider.start(provider_port)

    def keygen() -> str:
        out = subprocess.run([str(gateway_bin), "keygen"], check=True, capture_output=True)
        return out.stdout.decode().strip()

    env = {
        **os.environ,
        "UNDENIA_GATEWAY_SIGNING_KEY": keygen(),
        "UNDENIA_GATEWAY_TOKEN_KEY": keygen(),
        "UNDENIA_GATEWAY_ADMIN_TOKEN": keygen() + keygen(),
        "FAKE_PROVIDER_KEY": "unused-" + keygen()[:8],
    }
    cfg = work / "gateway.yaml"
    cfg.write_text(
        f"""listen: 127.0.0.1:{gw_port}
admin_listen: 127.0.0.1:{admin_port}
data_dir: {work / "data"}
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
otlp:
  grpc_listen: 127.0.0.1:{grpc_port}
sink:
  kind: none
"""
    )

    def token(agent: str) -> str:
        out = subprocess.run(
            [str(gateway_bin), "token", "--config", str(cfg), "--agent", agent, "--ttl", "3600"],
            check=True,
            capture_output=True,
            env=env,
        )
        return out.stdout.decode().strip()

    grpc_token, http_token = token("via-grpc"), token("via-http")

    def app_env(protocol: str, endpoint: str, bearer: str) -> dict[str, str]:
        e = {k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "OPENAI_"))} | {
            "APP_SERVICE": "logs-app",
            "OPENAI_BASE_URL": f"http://127.0.0.1:{provider_port}/v1",
            "OPENAI_API_KEY": "fake-provider-key",
            "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "true",
            "OTEL_EXPORTER_OTLP_PROTOCOL": protocol,
            "OTEL_EXPORTER_OTLP_HEADERS": f"authorization=Bearer%20{bearer}",
            "OTEL_EXPORTER_OTLP_COMPRESSION": "gzip",
            "OTEL_EXPORTER_OTLP_TIMEOUT": "3",
        }
        if protocol == "grpc":
            e["OTEL_EXPORTER_OTLP_ENDPOINT"] = endpoint
            e["OTEL_EXPORTER_OTLP_INSECURE"] = "true"
        else:
            e["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] = f"{endpoint}/v1/otlp/traces"
            e["OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"] = f"{endpoint}/v1/otlp/logs"
        return e

    grpc_url = f"http://127.0.0.1:{grpc_port}"
    http_url = f"http://127.0.0.1:{gw_port}"
    with process([str(gateway_bin), "serve", "--config", str(cfg)], env, work / "gateway.log"):
        wait_http(f"{http_url}/healthz")
        code, _ = run_app(app_env("grpc", grpc_url, grpc_token), work / "app-grpc.log")
        check(code == 0, "app exports traces and logs over OTLP/gRPC")
        code, _ = run_app(app_env("http/protobuf", http_url, http_token), work / "app-http.log")
        check(code == 0, "app exports traces and logs over OTLP/HTTP")
        code, secs = run_app(app_env("grpc", grpc_url, "not-a-token"), work / "app-bad.log")
        check(code == 0, "app still works when the gRPC listener refuses its token")
        code, secs = run_app(
            app_env("grpc", f"http://127.0.0.1:{dead_port}", grpc_token), work / "app-down.log"
        )
        print(f"     app run with the gRPC listener down: {secs:.1f} s")
        check(code == 0 and secs < 60, "app is neither broken nor held by an unreachable listener")
        time.sleep(3)  # held spans (logs_wait_ms) and the 1 s checkpoint

    export = work / "export.jsonl"
    with export.open("wb") as out:
        subprocess.run(
            [str(gateway_bin), "export", "--config", str(cfg)], check=True, stdout=out, env=env
        )
    identity = json.loads(
        subprocess.run(
            [str(gateway_bin), "identity", "--config", str(cfg)],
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
    check(rust.returncode == 0, "undenia-verify: intact")
    py = subprocess.run(
        [sys.executable, "-m", "undenia.cli", str(export), "--keys", str(keys)],
        capture_output=True,
        text=True,
        check=False,
    )
    check(py.returncode == 0, "undenia-verify-py: intact")

    raw = export.read_bytes()
    for label, value in {
        "prompt": app.PROMPT,
        "streamed prompt": app.STREAM_PROMPT,
        "tool arguments": "CANARY-TOOLARG-8103",
        "answer": fake_provider.ANSWER,
        "gRPC token": grpc_token,
        "HTTP token": http_token,
    }.items():
        check(value.encode() not in raw, f"export does not contain the {label}")

    events = [json.loads(line) for line in raw.splitlines()]
    declared = [e for e in events if "kind" in e and e["data"].get("source") == "declared"]

    def of(agent: str) -> list[dict[str, Any]]:
        return [e for e in declared if e["agent"]["id"] == agent]

    attrs = {"gen_ai.system": "openai"}
    expected_requests = sorted(
        folded(None, [record_digest("gen_ai.user.message", attrs, {"content": p})])
        for p in (app.PROMPT, app.STREAM_PROMPT)
    )
    expected_args = folded(
        None, [record_digest("gen_ai.tool.message", app.TOOL_LOG_ATTRIBUTES, app.TOOL_LOG_BODY)]
    )
    for agent in ("via-grpc", "via-http"):
        mine = of(agent)
        kinds = sorted(e["kind"] for e in mine)
        check(
            kinds == ["llm.request"] * 2 + ["llm.response"] * 2 + ["mcp.call", "mcp.result"],
            f"{agent}: two model calls and one tool call ({kinds})",
        )
        llm = [e for e in mine if e["kind"].startswith("llm.")]
        check(
            all(e["data"].get("body_log_records") == 1 for e in llm)
            and not any("body_missing" in e["data"] for e in llm),
            f"{agent}: every model call carries the hash of its log events",
        )
        requests = sorted(e["data"]["body_sha256"] for e in mine if e["kind"] == "llm.request")
        check(
            requests == expected_requests,
            f"{agent}: prompt hashes match the documented form of the log events",
        )
        call = next(e for e in mine if e["kind"] == "mcp.call")
        check(
            call["data"]["args_sha256"] == expected_args,
            f"{agent}: tool argument hash matches the documented form of its log event",
        )
        check(
            all(e["data"].get("declared_agent_id") == "invoice_agent" for e in mine),
            f"{agent}: claimed agent kept as declared_agent_id",
        )

    def normalized(agent: str) -> list[str]:
        out = []
        for e in of(agent):
            data = {k: v for k, v in e["data"].items() if k not in VOLATILE}
            out.append(json.dumps({"kind": e["kind"], "data": data}, sort_keys=True))
        return sorted(out)

    check(
        normalized("via-grpc") == normalized("via-http"),
        "OTLP/gRPC and OTLP/HTTP give the same evidence",
    )
    check(
        not any(e["agent"]["id"] not in ("via-grpc", "via-http") for e in declared),
        "nothing recorded from the refused and unreachable runs",
    )
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
