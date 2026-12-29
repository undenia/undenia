# SPDX-License-Identifier: Apache-2.0
"""Drives a real Dify through its console and service APIs, for the CI run.

``main`` (gateway up):
  1. creates the administrator, then runs ``configure_dify.py`` as a user
     would: ``model`` (installs the OpenAI-API-compatible plugin from the
     Marketplace, adds ``gpt-ci`` calling the gateway), ``mcp`` (server
     ``notes`` through the gateway), ``check`` (nothing bypasses);
  2. imports the agent app (``agent-app.yml``), turns on its OpenTelemetry
     traces to the gateway when Dify has the provider (``--otel``), and sends
     three messages through the service API: one that calls the MCP tool
     ``echo`` (streamed model calls), one whose tool fails (``explode``), one
     whose model call fails (HTTP 500 from the provider);
  3. adds ``direct-ci``, a model that calls a provider directly, and checks
     that ``configure_dify.py check`` reports it; imports the direct app.

``isolation`` (gateway stopped): the direct app (model called directly, traces
to the gateway when ``--otel``) still answers, quickly; the agent app's model
call fails fast instead of bypassing the gateway.

    python drive.py main|isolation --api http://127.0.0.1:5001 --state ci/state \
        --plugin <identifier> [--otel]

Environment: DIFY_EMAIL, DIFY_PASSWORD, UNDENIA_TOKEN (workspace token),
UNDENIA_APP_TOKEN (token of the apps' traces).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent  # integrations/dify
sys.path.insert(0, str(ROOT))

from configure_dify import PROVIDER, Console, DifyError, Secrets

GATEWAY = "http://undenia-gateway:8787"
PROMPT = "DIFY-PROMPT-MARK-9301 call the echo tool"
FAIL_TOOL = "DIFY-PROMPT-MARK-7713 FAIL-TOOL call the explode tool"
FAIL_MODEL = "DIFY-PROMPT-MARK-5527 FAIL-MODEL"
DIRECT = "DIFY-PROMPT-MARK-8840 say hello"
ANSWER = "DIFY-ANSWER-MARK-2208"


def step(message: str) -> None:
    print(f"== {message}", flush=True)


def configure(api: str, *args: str, token: str | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    if token is not None:
        env["UNDENIA_TOKEN"] = token
    command = [sys.executable, str(ROOT / "configure_dify.py"), "--dify", api, *args]
    done = subprocess.run(
        command, env=env, capture_output=True, text=True, timeout=900, check=False
    )
    print(done.stdout, end="")
    print(done.stderr, end="", file=sys.stderr)
    return done


def must(done: subprocess.CompletedProcess[str], what: str) -> None:
    if done.returncode != 0:
        raise SystemExit(f"{what}: configure_dify.py exited with {done.returncode}")


def import_app(console: Console, path: Path) -> str:
    answer = console.request(
        "POST", "/apps/imports", {"mode": "yaml-content", "yaml_content": path.read_text()}
    )
    if answer.get("status") == "pending":
        answer = console.request("POST", f"/apps/imports/{answer['id']}/confirm")
    if answer.get("status") not in {"completed", "completed-with-warnings"}:
        raise SystemExit(f"import of {path.name}: {answer.get('status')} {answer.get('error')}")
    app_id = str(answer["app_id"])
    print(f"imported {path.name}: app {app_id} ({answer.get('status')})")
    return app_id


def app_key(console: Console, app_id: str) -> str:
    return str(console.request("POST", f"/apps/{app_id}/api-keys")["token"])


def chat(api: str, key: str, query: str, timeout: float = 180) -> dict[str, Any]:
    """Send one message through the service API (streaming); summarise the events."""
    body = {"inputs": {}, "query": query, "response_mode": "streaming", "user": "ci-user"}
    request = urllib.request.Request(
        f"{api}/v1/chat-messages", data=json.dumps(body).encode(), method="POST"
    )
    request.add_header("content-type", "application/json")
    request.add_header("authorization", f"Bearer {key}")
    started = time.monotonic()
    events: list[str] = []
    answer = ""
    error = ""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            for raw in response:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    event = json.loads(line[5:])
                except ValueError:
                    continue
                kind = str(event.get("event"))
                events.append(kind)
                if kind in {"message", "agent_message"}:
                    answer += str(event.get("answer") or "")
                if kind == "error":
                    error = str(event.get("code") or event.get("message") or "error")[:200]
    except urllib.error.HTTPError as http_error:
        error = f"HTTP {http_error.code}"
    took = time.monotonic() - started
    summary = {"events": sorted(set(events)), "answer": answer, "error": error, "seconds": took}
    shown = {**summary, "answer": f"{len(answer)} characters"}
    print(f"message ({query[:24]}...): {json.dumps(shown)}")
    return summary


def add_direct_model(console: Console) -> None:
    console.request(
        "POST",
        f"/workspaces/current/model-providers/{PROVIDER}/models/credentials",
        {
            "model": "direct-ci",
            "model_type": "llm",
            "name": "direct",
            "credentials": {
                "api_key": "direct-provider-key",
                "endpoint_url": "http://direct-provider:9000/v1",
                "mode": "chat",
                "context_size": "4096",
                "max_tokens_to_sample": "512",
            },
        },
    )


def main_phase(args: argparse.Namespace, console: Console) -> None:
    api = args.api
    step("administrator")
    console.setup(os.environ["DIFY_EMAIL"], "CI admin", os.environ["DIFY_PASSWORD"])
    console.login(os.environ["DIFY_EMAIL"], os.environ["DIFY_PASSWORD"])

    step("configure_dify.py model")
    must(
        configure(
            api,
            "model",
            "--gateway",
            GATEWAY,
            "--model",
            "gpt-ci",
            "--plugin",
            args.plugin,
            "--set-default",
        ),
        "model",
    )
    step("configure_dify.py model (again: rotation updates the same credential)")
    must(
        configure(api, "model", "--gateway", GATEWAY, "--model", "gpt-ci", "--plugin", args.plugin),
        "model",
    )
    step("configure_dify.py mcp")
    must(configure(api, "mcp", "--gateway", GATEWAY, "--server", "notes"), "mcp")
    must(configure(api, "mcp", "--gateway", GATEWAY, "--server", "notes"), "mcp (again)")
    step("configure_dify.py check")
    must(configure(api, "check", "--gateway", GATEWAY), "check")

    step("agent app")
    agent = import_app(console, HERE / "agent-app.yml")
    app_token = os.environ["UNDENIA_APP_TOKEN"]
    if args.otel:
        must(
            configure(
                api,
                "trace",
                "--gateway",
                GATEWAY,
                "--app",
                agent,
                "--service-name",
                "dify-ci-agent",
                token=app_token,
            ),
            "trace",
        )
    key = app_key(console, agent)
    ok = chat(api, key, PROMPT)
    if ANSWER not in ok["answer"] or ok["error"]:
        raise SystemExit("the agent did not answer after calling echo")
    failed_tool = chat(api, key, FAIL_TOOL)
    if ANSWER not in failed_tool["answer"]:
        raise SystemExit("the agent did not answer after the failed tool call")
    failed_model = chat(api, key, FAIL_MODEL)
    if not failed_model["error"]:
        raise SystemExit("the failed model call did not fail")

    step("bypass: a model that calls a provider directly")
    add_direct_model(console)
    done = configure(api, "check", "--gateway", GATEWAY)
    if done.returncode != 1 or "direct-ci" not in done.stdout:
        raise SystemExit("configure_dify.py check did not report the direct model")
    direct = import_app(console, HERE / "direct-app.yml")
    if args.otel:
        must(
            configure(
                api,
                "trace",
                "--gateway",
                GATEWAY,
                "--app",
                direct,
                "--service-name",
                "dify-ci-direct",
                token=app_token,
            ),
            "trace (direct app)",
        )
    direct_key = app_key(console, direct)
    warm = chat(api, direct_key, DIRECT)
    if warm["error"] or not warm["answer"]:
        raise SystemExit("the direct app did not answer")
    keys = {"agent": key, "direct": direct_key, "warm_seconds": warm["seconds"]}
    (args.state / "apps.json").write_text(json.dumps(keys))
    if args.otel:
        step("waiting for the trace exports (Celery worker)")
        time.sleep(45)


def isolation_phase(args: argparse.Namespace) -> None:
    keys = json.loads((args.state / "apps.json").read_text())
    step("gateway down: the direct app still answers")
    direct = chat(args.api, keys["direct"], DIRECT, timeout=60)
    if direct["error"] or not direct["answer"]:
        raise SystemExit("gateway down: the direct app did not answer")
    if direct["seconds"] > max(15.0, 5 * float(keys["warm_seconds"])):
        raise SystemExit(f"gateway down: the direct app answered in {direct['seconds']:.1f} s")
    step("gateway down: the agent's model call fails instead of bypassing the gateway")
    agent = chat(args.api, keys["agent"], PROMPT, timeout=120)
    if not agent["error"] or ANSWER in agent["answer"]:
        raise SystemExit("gateway down: the agent answered")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["main", "isolation"])
    parser.add_argument("--api", default="http://127.0.0.1:5001")
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--plugin", default="")
    parser.add_argument("--otel", action="store_true")
    args = parser.parse_args()
    secrets = Secrets()
    secrets.add(os.environ.get("DIFY_PASSWORD"), os.environ.get("UNDENIA_TOKEN"))
    try:
        if args.phase == "main":
            main_phase(args, Console(args.api, secrets))
        else:
            isolation_phase(args)
    except DifyError as error:
        print(f"error: {secrets.redact(str(error))}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
