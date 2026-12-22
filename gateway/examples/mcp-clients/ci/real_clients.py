# SPDX-License-Identifier: Apache-2.0
"""Real MCP clients, run headless, call a tool through undenia-gateway (#52).

For each client that has a headless mode and accepts a custom model endpoint,
the script installs nothing itself (CI installs the clients), writes the
client's MCP configuration exactly as printed by ``undenia-gateway
mcp-config`` (stdio server wrapped by ``mcp-stdio``), points the client at a
scripted local model (``fake_llm.py``: no account, no API key, no network),
asks it to call the ``echo`` tool, then verifies the gateway export with both
verifiers and checks that the call was recorded and attributed to the
client's token, without the argument in clear.

    python real_clients.py --bin-dir ../../../../target/debug --clients claude-code,codex

A client whose binary is missing is reported as skipped (exit code 0 only if
every requested client ran, unless --allow-missing).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from e2e import check, free_port, process, wait_http

HERE = Path(__file__).resolve().parent
SERVER = HERE / "test_server.py"
FAKE = HERE / "fake_llm.py"
MARKER = "PAYROLL-MARK-REAL-0042"
PROMPT = "Call the echo tool once with the text given by the tool schema, then stop."


class Run:
    """One client run: paths and environment."""

    def __init__(self, client: str, work: Path, llm: str, base_env: dict[str, str]) -> None:
        self.client = client
        self.home = work / f"home-{client}"
        self.project = work / f"project-{client}"
        self.home.mkdir()
        self.project.mkdir()
        self.llm = llm
        self.env = base_env | {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_DATA_HOME": str(self.home / ".local/share"),
            "XDG_STATE_HOME": str(self.home / ".local/state"),
            "XDG_CACHE_HOME": str(self.home / ".cache"),
            "PWD": str(self.project),
        }

    def write(self, rel: str, text: str, base: Path | None = None) -> Path:
        p = (base or self.home) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p


def claude_code(r: Run, snippet: str, server: str) -> list[str]:
    cfg = r.write("mcp.json", snippet)
    r.env |= {
        "ANTHROPIC_BASE_URL": r.llm,
        "ANTHROPIC_API_KEY": "unused",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_TELEMETRY": "1",
        # MCP tools are loaded up front, not through tool search.
        "ENABLE_TOOL_SEARCH": "false",
    }
    return [
        "claude",
        "-p",
        PROMPT,
        "--mcp-config",
        str(cfg),
        "--strict-mcp-config",
        "--allowedTools",
        f"mcp__{server}__echo",
        "--model",
        "claude-sonnet-4-5",
        "--max-turns",
        "3",
        "--output-format",
        "json",
    ]


def codex(r: Run, snippet: str, server: str) -> list[str]:
    r.write(
        ".codex/config.toml",
        f"""model = "fake-model"
model_provider = "fake"
approval_policy = "never"

[model_providers.fake]
name = "Scripted local model"
base_url = "{r.llm}/v1"
env_key = "FAKE_LLM_KEY"
wire_api = "responses"

{snippet}# Headless run: no one to approve; the gateway policy still applies.
default_tools_approval_mode = "approve"
# Wait for the server before the first model request.
required = true
""",
    )
    r.env |= {"FAKE_LLM_KEY": "unused", "CODEX_HOME": str(r.home / ".codex")}
    return [
        "codex",
        "exec",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
        "-C",
        str(r.project),
        PROMPT,
    ]


def gemini(r: Run, snippet: str, server: str) -> list[str]:
    settings = json.loads(snippet)
    settings["mcpServers"][server]["trust"] = True
    settings |= {
        "security": settings.get("security", {}) | {"auth": {"selectedType": "gemini-api-key"}},
        "privacy": {"usageStatisticsEnabled": False},
        "general": {"disableAutoUpdate": True},
    }
    r.write(".gemini/settings.json", json.dumps(settings, indent=2))
    r.env |= {
        "GEMINI_API_KEY": "unused",
        "GOOGLE_GEMINI_BASE_URL": r.llm,
        "GEMINI_CLI_TRUST_WORKSPACE": "true",
    }
    return ["gemini", "-p", PROMPT, "-m", "gemini-2.5-flash", "--yolo"]


def opencode(r: Run, snippet: str, server: str) -> list[str]:
    cfg = json.loads(snippet)
    cfg |= {
        "model": "fake/fake-model",
        "provider": {
            "fake": {
                "npm": "@ai-sdk/openai-compatible",
                "name": "Scripted local model",
                "options": {"baseURL": f"{r.llm}/v1", "apiKey": "unused"},
                "models": {"fake-model": {"name": "fake-model", "tool_call": True}},
            }
        },
        "permission": {"*": "allow"},
        "autoupdate": False,
        "share": "disabled",
    }
    r.write("opencode.json", json.dumps(cfg, indent=2), base=r.project)
    return ["opencode", "run", "--model", "fake/fake-model", PROMPT]


def goose(r: Run, snippet: str, server: str) -> list[str]:
    r.write(
        ".config/goose/config.yaml",
        f"GOOSE_PROVIDER: openai\nGOOSE_MODEL: fake-model\n{snippet}",
    )
    r.env |= {
        "OPENAI_HOST": r.llm,
        "OPENAI_API_KEY": "unused",
        "GOOSE_DISABLE_KEYRING": "1",
        "GOOSE_MODE": "auto",
    }
    return ["goose", "run", "--no-session", "-t", PROMPT]


RUNNERS: dict[str, Callable[[Run, str, str], list[str]]] = {
    "claude-code": claude_code,
    "codex": codex,
    "gemini": gemini,
    "opencode": opencode,
    "goose": goose,
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--clients", default=",".join(RUNNERS))
    parser.add_argument("--allow-missing", action="store_true")
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    gateway_bin = (args.bin_dir / "undenia-gateway").resolve()
    verify_bin = (args.bin_dir / "undenia-verify").resolve()
    clients = [c for c in args.clients.split(",") if c]
    work = Path(tempfile.mkdtemp(prefix="undenia-real-clients-"))
    print(f"work directory: {work}")
    gw_port, admin_port, llm_port = free_port(), free_port(), free_port()
    gateway_url = f"http://127.0.0.1:{gw_port}"
    llm = f"http://127.0.0.1:{llm_port}"

    def keygen() -> str:
        out = subprocess.run([str(gateway_bin), "keygen"], check=True, capture_output=True)
        return out.stdout.decode().strip()

    base_env = {k: v for k, v in os.environ.items() if not k.startswith("UNDENIA_")}
    base_env |= {"NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}
    gw_env = base_env | {
        "UNDENIA_GATEWAY_SIGNING_KEY": keygen(),
        "UNDENIA_GATEWAY_TOKEN_KEY": keygen(),
        "UNDENIA_GATEWAY_ADMIN_TOKEN": keygen() + keygen(),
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
recording:
  store_bodies: false
  checkpoint_every_secs: 1
sink:
  kind: none
"""
    )
    ran: list[str] = []
    missing: list[str] = []
    tokens: dict[str, str] = {}
    with (
        process(
            [sys.executable, str(FAKE), "--port", str(llm_port), "--marker", MARKER]
            + ["--log", str(work / "llm-requests.jsonl")],
            base_env,
            work / "fake-llm.log",
        ),
        process(
            [str(gateway_bin), "serve", "--config", str(gw_cfg)], gw_env, work / "gateway.log"
        ) as gw,
    ):
        wait_http(f"{gateway_url}/healthz")
        wait_http(f"{llm}/v1/models")
        for client in clients:
            exe = {"claude-code": "claude"}.get(client, client)
            if shutil.which(exe) is None:
                print(f"skip {client}: `{exe}` not installed")
                missing.append(client)
                continue
            server = f"real-{client}"
            tokens[client] = subprocess.run(
                [str(gateway_bin), "token", "-c", str(gw_cfg), "--agent", f"real-{client}"],
                check=True,
                capture_output=True,
                env=gw_env,
                text=True,
            ).stdout.strip()
            snippet = subprocess.run(
                [str(gateway_bin), "mcp-config", "--client", client, "--server", server]
                + ["--gateway", gateway_url, "--bin", str(gateway_bin)]
                + ["--", sys.executable, str(SERVER)],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            r = Run(client, work, llm, base_env | {"UNDENIA_GATEWAY_TOKEN": tokens[client]})
            cmd = RUNNERS[client](r, snippet, server)
            log = work / f"{client}.log"
            started = time.monotonic()
            with log.open("wb") as out:
                try:
                    proc = subprocess.run(
                        cmd,
                        check=False,
                        cwd=r.project,
                        env=r.env,
                        stdout=out,
                        stderr=subprocess.STDOUT,
                        stdin=subprocess.DEVNULL,
                        timeout=args.timeout,
                    )
                    code: int | str = proc.returncode
                except subprocess.TimeoutExpired:
                    code = "timeout"
            print(f"{client}: exit {code} in {time.monotonic() - started:.0f}s (log: {log})")
            if code != 0:
                print(log.read_text(errors="replace")[-4000:])
            check(code == 0, f"{client}: headless run finished")
            ran.append(client)
        time.sleep(2.5)
        gw.terminate()
        gw.wait(timeout=20)

    export = work / "export.jsonl"
    with export.open("wb") as out:
        subprocess.run(
            [str(gateway_bin), "export", "-c", str(gw_cfg)], check=True, stdout=out, env=gw_env
        )
    identity = json.loads(
        subprocess.run(
            [str(gateway_bin), "identity", "-c", str(gw_cfg)],
            check=True,
            capture_output=True,
            env=gw_env,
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
    rust = subprocess.run([str(verify_bin), str(export), "--keys", str(keys)], check=False)
    check(rust.returncode == 0, "undenia-verify: intact")
    py = subprocess.run(
        [sys.executable, "-m", "undenia.cli", str(export), "--keys", str(keys)], check=False
    )
    check(py.returncode == 0, "undenia-verify-py: intact")
    raw = export.read_bytes()
    check(MARKER.encode() not in raw, "the tool argument is not in clear in the export")
    events: list[dict[str, Any]] = [json.loads(x) for x in raw.splitlines()]
    for client in ran:
        check(tokens[client].encode() not in raw, f"{client}: token not in the export")
        calls = [
            e
            for e in events
            if e.get("kind") == "mcp.call" and e["data"]["server"] == f"real-{client}"
        ]
        results = [
            e
            for e in events
            if e.get("kind") == "mcp.result" and e["data"]["server"] == f"real-{client}"
        ]
        check(any(e["data"]["tool"] == "echo" for e in calls), f"{client}: echo call recorded")
        check(
            all(e["agent"]["id"] == f"real-{client}" for e in calls),
            f"{client}: attributed to the client's token",
        )
        check(any(e["data"]["status"] == "ok" for e in results), f"{client}: result recorded")
    if missing and not args.allow_missing:
        print(f"FAIL missing clients: {missing}")
        return 1
    if not args.keep:
        shutil.rmtree(work)
    print(f"all checks passed for: {', '.join(ran) or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
