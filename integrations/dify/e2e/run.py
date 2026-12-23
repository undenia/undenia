# SPDX-License-Identifier: Apache-2.0
"""Local end-to-end check of the Dify setup (#72), without Docker.

Starts on loopback a fake OpenAI provider and ``undenia-gateway``, then runs
Dify's own code against the gateway, each in a throw-away environment (their
dependencies and Dify's licence stay out of this project's lock file):

- Dify's OpenAI-API-compatible model provider plugin (the Marketplace package
  pinned in ``examples/compose/ci/dify-versions.txt``), with the credentials
  ``configure_dify.py model`` writes (``plugin_calls.py``);
- Dify's OpenTelemetry trace provider (``dify-trace-otel`` from Dify's source
  at the tested release), with the settings ``configure_dify.py trace`` writes
  (``trace_export.py``).

The export is then checked with both verifiers and :mod:`checks`: model calls
observed by the gateway, Dify's spans declared, failures recorded or
classified, nothing in clear. MCP calls and the whole Dify are covered by the
Docker Compose run (``examples/compose/ci/run.sh``), in CI.

    uv run --no-sync python e2e/run.py --bin-dir ../../target/debug [--dify 1.21.0] [--capture]

``--dify-src`` uses a Dify checkout instead of cloning ``--dify``;
``--plugin-dir`` an extracted plugin package instead of downloading it.
Exit code 0 when every check passes.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
COMPOSE = ROOT / "examples" / "compose"
FIXTURES = ROOT / "tests" / "fixtures"
sys.path.insert(0, str(HERE))

from checks import Expectations, check_export, count_leaks, parse_events

CANARIES = {
    "PROMPT": "DIFY-E2E-PROMPT-MARK-3318",
    "FAIL_PROMPT": "DIFY-E2E-PROMPT-MARK-4402 FAIL-MODEL",
    "ANSWER": "DIFY-E2E-ANSWER-MARK-9024",
    "TOOL_ARGS": "DIFY-E2E-ARGS-MARK-6107",
    "TOOL_RESULT": "DIFY-E2E-RESULT-MARK-7740",
    "USER_ID": "dify-e2e-end-user-5521",
    "SESSION_ID": "dify-e2e-conversation-8812",
}
PROVIDER_KEY = "provider-key-TEST-0072"
MARKETPLACE = "https://marketplace.dify.ai/api/v1/plugins"
# The Marketplace refuses urllib's default User-Agent.
USER_AGENT = {"user-agent": "undenia-dify-e2e/0.1"}


def get(url: str, timeout: float) -> bytes:
    request = urllib.request.Request(url, headers=USER_AGENT)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data: bytes = response.read()
    return data


def latest_plugin() -> str:
    """Unique identifier of the newest OpenAI-API-compatible plugin release."""
    url = f"{MARKETPLACE}/langgenius/openai_api_compatible/versions?page=1&page_size=1"
    data = json.loads(get(url, 60))
    return str(data["data"]["versions"][0]["unique_identifier"])


def versions() -> dict[str, str]:
    found = {}
    for line in (COMPOSE / "ci" / "dify-versions.txt").read_text().splitlines():
        parts = line.split()
        if len(parts) == 2 and not line.startswith("#"):
            found[parts[0]] = parts[1]
    return found


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_http(url: str, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            with urllib.request.urlopen(url, timeout=2):
                return
        except Exception:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)


FAILED: list[str] = []


def check(condition: bool, message: str) -> None:
    print(("ok: " if condition else "FAILED: ") + message, flush=True)
    if not condition:
        FAILED.append(message)


@contextlib.contextmanager
def process(args: list[str], env: dict[str, str], log: Path) -> Iterator[subprocess.Popen[bytes]]:
    with log.open("wb") as out:
        proc = subprocess.Popen(args, env=env, stdout=out, stderr=subprocess.STDOUT)
        try:
            yield proc
        finally:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()


def fetch_plugin(identifier: str, dest: Path) -> Path:
    """Download the Marketplace package and extract it (names checked)."""
    query = urllib.parse.urlencode({"unique_identifier": identifier})
    data = get(f"{MARKETPLACE}/download?{query}", 120)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            target = (dest / name).resolve()
            if not target.is_relative_to(dest.resolve()):
                raise SystemExit(f"unsafe name in the plugin package: {name!r}")
        archive.extractall(dest)
    return dest


def fetch_dify(version: str, dest: Path) -> Path:
    """Dify's trace provider packages at a release tag (sparse clone)."""
    subprocess.run(
        [
            "git",
            "clone",
            "-q",
            "--depth",
            "1",
            "--branch",
            version,
            "--filter=blob:none",
            "--sparse",
            "https://github.com/langgenius/dify.git",
            str(dest),
        ],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(dest), "sparse-checkout", "set", "api/providers/trace"], check=True
    )
    return dest / "api" / "providers" / "trace"


def plugin_requirements(plugin_dir: Path) -> list[str]:
    project = tomllib.loads((plugin_dir / "pyproject.toml").read_text())
    return [str(d) for d in project["project"]["dependencies"]]


def json_lines(text: str) -> dict[str, dict[str, Any]]:
    steps = {}
    for line in text.splitlines():
        if line.startswith("{"):
            item = json.loads(line)
            steps[str(item["step"])] = item
    return steps


def scrub(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "MARK")
        return value
    if isinstance(value, dict):
        return {k: scrub(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, secrets) for v in value]
    return value


def main() -> int:
    known = versions()
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument(
        "--dify",
        default="locked",
        help="Dify release tag, a key of dify-versions.txt (otel-lowest, locked) or latest",
    )
    parser.add_argument("--dify-src", type=Path, help="api/providers/trace of a Dify checkout")
    parser.add_argument("--plugin", default=known["plugin"], help="unique identifier or latest")
    parser.add_argument("--plugin-dir", type=Path)
    parser.add_argument("--python", default="3.12", help="Python for Dify's code")
    parser.add_argument("--capture", action="store_true", help="write the test fixtures")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    work = Path(tempfile.mkdtemp(prefix="dify-e2e-"))
    print(f"work dir: {work}")

    args.dify = known.get(args.dify, args.dify)
    if args.plugin == "latest":
        args.plugin = latest_plugin()
    if args.dify.lower() == "latest":
        tags = subprocess.run(
            ["git", "ls-remote", "--tags", "--refs", "https://github.com/langgenius/dify.git"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        names = [line.rsplit("/", 1)[1] for line in tags.splitlines()]
        releases = [n for n in names if all(p.isdigit() for p in n.split("."))]
        args.dify = max(releases, key=lambda n: tuple(int(p) for p in n.split(".")))
    trace_src = args.dify_src or fetch_dify(args.dify, work / "dify")
    plugin_dir = args.plugin_dir or fetch_plugin(args.plugin, work / "plugin")
    plugin_version = args.plugin.split("@", 1)[0].split(":")[-1]
    print(f"Dify {args.dify} trace provider, plugin {args.plugin.split('@', 1)[0]}")

    keys = {
        name: subprocess.run(
            [str(gateway_bin), "keygen"], check=True, capture_output=True, text=True
        ).stdout.strip()
        for name in ("SIGNING", "TOKEN", "ADMIN")
    }
    provider_port, gw_port = free_port(), free_port()
    gateway = f"http://127.0.0.1:{gw_port}"
    down = f"http://127.0.0.1:{free_port()}"
    gw_cfg = work / "gateway.yaml"
    gw_cfg.write_text(
        f"""listen: 127.0.0.1:{gw_port}
admin_listen: 127.0.0.1:{free_port()}
data_dir: {work / "gateway-data"}
identity:
  signing_key: {{ env: UNDENIA_GATEWAY_SIGNING_KEY }}
auth:
  token_key: {{ env: UNDENIA_GATEWAY_TOKEN_KEY }}
  max_token_ttl_secs: 2592000
admin:
  token: {{ env: UNDENIA_GATEWAY_ADMIN_TOKEN }}
upstreams:
  - name: openai
    kind: openai
    base_url: http://127.0.0.1:{provider_port}
    api_key: {{ env: OPENAI_API_KEY }}
otlp:
  enabled: true
recording:
  store_bodies: false
  checkpoint_every_secs: 1
sink:
  kind: none
"""
    )
    gw_env = {
        **os.environ,
        "UNDENIA_GATEWAY_SIGNING_KEY": keys["SIGNING"],
        "UNDENIA_GATEWAY_TOKEN_KEY": keys["TOKEN"],
        "UNDENIA_GATEWAY_ADMIN_TOKEN": keys["ADMIN"] * 2,
        "OPENAI_API_KEY": PROVIDER_KEY,
    }

    def token(agent: str) -> str:
        return subprocess.run(
            [
                str(gateway_bin),
                "token",
                "--config",
                str(gw_cfg),
                "--agent",
                agent,
                "--ttl",
                "2592000",
            ],
            env=gw_env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    workspace_token, app_token = token("dify-e2e"), token("dify-e2e-app")
    capture_file = work / "provider-requests.jsonl"
    provider_env = {
        **os.environ,
        "FAKE_PROVIDER_PORT": str(provider_port),
        "FAKE_PROVIDER_KEY": PROVIDER_KEY,
        "STATE_DIR": str(work / "state"),
        "CAPTURE_FILE": str(capture_file),
    }
    (work / "state").mkdir()
    canary_env = {**os.environ, **CANARIES}
    uv = shutil.which("uv") or "uv"
    with (
        process(
            [sys.executable, str(COMPOSE / "ci" / "fake_provider.py")],
            provider_env,
            work / "provider.log",
        ),
        process([str(gateway_bin), "serve", "--config", str(gw_cfg)], gw_env, work / "gateway.log"),
    ):
        wait_http(f"{gateway}/healthz")
        # 1. Dify's model provider plugin through the gateway.
        command = [uv, "run", "-q", "--no-project", "--python", args.python]
        for requirement in plugin_requirements(plugin_dir):
            command += ["--with", requirement]
        done = subprocess.run(
            [*command, "python", str(HERE / "plugin_calls.py"), str(plugin_dir), gateway, down],
            env={**canary_env, "UNDENIA_TOKEN": workspace_token},
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
        steps = json_lines(done.stdout)
        if done.returncode != 0:
            print(done.stderr[-3000:], file=sys.stderr)
        check(done.returncode == 0, "Dify's OpenAI-API-compatible plugin ran against the gateway")
        check(
            steps.get("validate", {}).get("ok") is True,
            "plugin: credentials validated through the gateway",
        )
        check(steps.get("blocking", {}).get("ok") is True, "plugin: blocking model call answered")
        check(
            steps.get("stream", {}).get("tool_calls") == ["echo"],
            "plugin: streamed model call returned the tool call",
        )
        for step in ("provider-error", "token-refused", "gateway-down"):
            item = steps.get(step, {})
            check(item.get("ok") is True, f"plugin: {step} raised {item.get('raised')}")
        check(
            float(steps.get("gateway-down", {}).get("seconds", 99)) < 15,
            "plugin: gateway down fails fast instead of bypassing the gateway",
        )

        # 2. Dify's OpenTelemetry trace provider to the gateway's OTLP receiver.
        trace_cmd = [
            uv,
            "run",
            "-q",
            "--no-project",
            "--python",
            args.python,
            "--with",
            str(trace_src / "trace-sdk"),
            "--with",
            str(trace_src / "trace-otel"),
            "python",
            str(HERE / "trace_export.py"),
            f"{gateway}/v1/otlp/traces",
            f"{down}/v1/otlp/traces",
        ]
        if args.capture:
            trace_cmd += ["--capture", str(work / "capture")]
        done = subprocess.run(
            trace_cmd,
            env={**canary_env, "UNDENIA_TOKEN": app_token, "SERVICE_NAME": "dify-e2e-app"},
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
        steps = json_lines(done.stdout)
        if done.returncode != 0:
            print(done.stderr[-3000:], file=sys.stderr)
        check(
            done.returncode == 0,
            f"Dify {args.dify}'s OpenTelemetry provider ran against the gateway",
        )
        check(steps.get("verify", {}).get("ok") is True, "traces: settings verified by the gateway")
        for step in ("message", "tool", "workflow"):
            check(steps.get(step, {}).get("ok") is True, f"traces: {step} trace accepted")
        check(
            steps.get("verify-refused", {}).get("ok") is True,
            "traces: refused token fails verification "
            f"({steps.get('verify-refused', {}).get('code')})",
        )
        check(
            steps.get("export-refused", {}).get("raised") == "ExportRejectedError",
            "traces: refused token: export rejected (Dify drops the unit, the app is not affected)",
        )
        down_step = steps.get("gateway-down", {})
        check(
            down_step.get("raised") == "ExportRetryableError"
            and float(down_step.get("seconds", 99)) < 15,
            "traces: gateway down: retryable error, raised fast in Dify's trace worker",
        )
        time.sleep(2.5)  # checkpoint every second

    requests = [json.loads(line) for line in capture_file.read_text().splitlines()]
    check(
        all(r["auth"] == f"Bearer {PROVIDER_KEY}" for r in requests),
        "the provider only ever saw the provider key (never the gateway token)",
    )

    export = work / "export.jsonl"
    with export.open("wb") as out:
        subprocess.run(
            [str(gateway_bin), "export", "--config", str(gw_cfg)],
            env=gw_env,
            stdout=out,
            check=True,
        )
    identity = json.loads(
        subprocess.run(
            [str(gateway_bin), "identity", "--config", str(gw_cfg)],
            env=gw_env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )
    trusted = work / "keys.json"
    trusted.write_text(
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
        [str(verify_bin), str(export), "--keys", str(trusted)],
        capture_output=True,
        text=True,
        check=False,
    )
    check(rust.returncode == 0, "undenia-verify: intact")
    py = subprocess.run(
        [sys.executable, "-m", "undenia.cli", str(export), "--keys", str(trusted)],
        capture_output=True,
        text=True,
        check=False,
    )
    check(py.returncode == 0, "undenia-verify-py: intact")

    raw = export.read_bytes()
    observed = [
        e
        for e in parse_events(raw)
        if e["kind"] == "llm.request" and e["data"].get("source") != "declared"
    ]
    check(
        len(requests) == len(observed),
        f"every request that reached the provider was recorded ({len(requests)}); "
        "refused and gateway-down calls reached nothing",
    )
    secrets = [*CANARIES.values(), PROVIDER_KEY, workspace_token, app_token, "e2e-user"]
    check(
        count_leaks(raw, secrets) == 0,
        f"the export holds none of the {len(secrets)} prompt, answer, tool, user, key "
        "and token values",
    )
    expect = Expectations(
        agent="dify-e2e",
        min_model_calls=4,
        mcp_server=None,
        declared_agent="dify-e2e-app",
        declared_services=("dify-e2e-app",),
        declared_tools=("echo", "tool_explode"),
        declared_failed_tool="tool_explode",
    )
    try:
        for line in check_export(raw, expect):
            check(True, line)
    except AssertionError as error:
        check(False, str(error))

    if args.capture:
        scrub_list = [*CANARIES.values(), PROVIDER_KEY, workspace_token, "e2e-user"]
        bodies = [{"path": r["path"], "body": scrub(r["body"], scrub_list)} for r in requests]
        (FIXTURES / f"plugin-requests-{plugin_version}.json").write_text(
            json.dumps(bodies, indent=1, sort_keys=True) + "\n"
        )
        otlp = json.loads((work / "capture" / "otlp-requests.json").read_text())
        (FIXTURES / f"otlp-dify-{args.dify}.json").write_text(json.dumps(otlp, indent=1) + "\n")
        events = parse_events(raw)
        # Events only: checkpoints carry the gateway's public key, which secret
        # scanners cannot tell from a credential.
        (FIXTURES / "export-e2e.jsonl").write_text(
            "".join(json.dumps(e, sort_keys=True) + "\n" for e in events)
        )
        print(
            f"fixtures written ({len(bodies)} requests, {len(otlp)} OTLP requests, "
            f"{len(events)} events)"
        )
    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    if FAILED:
        print(f"{len(FAILED)} check(s) failed", file=sys.stderr)
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
