# SPDX-License-Identifier: Apache-2.0
"""A real AutoGPT (official all-in-one image), driven through its API.

Creates an account, an API key, the credentials that hold the gateway token and
the agents, then runs them (``/api/v2``) and asks the chat.
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import harness

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "significantgravitas/autogpt"
EMAIL, PASSWORD = "alice.canary@example.com", "Canary-Password-1!"
ORIGIN = "http://localhost:3000"
CERT = "/etc/ssl/undenia-e2e.pem"
NGINX = "/opt/autogpt/single-container/nginx/nginx.conf"
PERMISSIONS = [
    *("EXECUTE_GRAPH", "READ_GRAPH", "WRITE_GRAPH", "READ_RUN", "WRITE_RUN", "RUN_AGENT"),
    *("READ_LIBRARY", "WRITE_LIBRARY", "MANAGE_INTEGRATIONS", "READ_INTEGRATIONS"),
]
# Ids of the blocks, the same in every AutoGPT.
AI_TEXT, MCP_TOOL, OUTPUT = (
    "1f292d4a-41a4-4977-9684-7c8d560b9f91",
    "a0a4b1c2-d3e4-4f56-a7b8-c9d0e1f2a3b4",
    "363ae599-353e-4804-937e-b2ee3cef3da4",
)


def image(which: str) -> str:
    """The image for ``lowest`` or ``tested`` (pinned by digest), or the ``latest`` tag."""
    for line in (ROOT / "e2e" / "autogpt-versions.txt").read_text().splitlines():
        if line.startswith(f"{which} "):
            _, version, digest = line.split()
            return f"{REPOSITORY}:v{version}@{digest}"
    if which != "latest":
        raise SystemExit(f"unknown version {which}")
    return f"{REPOSITORY}:latest"


def docker(*args: str, env: dict[str, str] | None = None) -> str:
    out = subprocess.run(
        ["docker", *args],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
    )
    return out.stdout + out.stderr


def host_address() -> str:
    """The address of this host, as containers of the default network see it."""
    return docker(
        "network", "inspect", "bridge", "--format", "{{(index .IPAM.Config 0).Gateway}}"
    ).strip()


class AutoGPT:
    """One AutoGPT on loopback. Use as a context manager."""

    def __init__(self, ref: str, env: dict[str, str], cert: Path) -> None:
        self.ref, self.cert = ref, cert
        self.port = harness.free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.name = f"undenia-autogpt-{os.getpid()}-{self.port}"
        self.env = {
            **env,
            # The authorities of the image, and the certificate of the test.
            "SSL_CERT_FILE": CERT,
        }
        # Older images download two files of tiktoken when they start. Where that is
        # refused, this folder holds them (it is /opt/tiktoken in the later images).
        self.tiktoken = os.environ.get("AUTOGPT_TIKTOKEN_DIR")
        if self.tiktoken:
            self.env["TIKTOKEN_CACHE_DIR"] = "/opt/tiktoken"
        jar = urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        self.opener = urllib.request.build_opener(jar)
        self.session: dict[str, str] = {}
        self.key: dict[str, str] = {}

    def __enter__(self) -> AutoGPT:
        try:
            self._start()
        except BaseException:
            self.__exit__()
            raise
        return self

    def _start(self) -> None:
        names = [a for k in self.env for a in ("-e", k)]
        port = f"127.0.0.1:{self.port}:3000"
        docker("create", "--name", self.name, "-p", port, *names, self.ref, env=self.env)
        bundle = self.cert.parent / "bundle.pem"
        docker("cp", f"{self.name}:/etc/ssl/certs/ca-certificates.crt", str(bundle))
        bundle.write_bytes(bundle.read_bytes() + self.cert.read_bytes())
        docker("cp", str(bundle), f"{self.name}:{CERT}")
        if self.tiktoken:
            docker("cp", self.tiktoken + "/.", f"{self.name}:/opt/tiktoken")
        if not Path("/proc/net/if_inet6").exists():
            # nginx in the image listens on IPv6 too, and stops on a host without it.
            conf = self.cert.parent / "nginx.conf"
            docker("cp", f"{self.name}:{NGINX}", str(conf))
            lines = conf.read_text().splitlines(keepends=True)
            conf.write_text("".join(line for line in lines if "listen [::]" not in line))
            docker("cp", str(conf), f"{self.name}:{NGINX}")
        docker("start", self.name)
        self._wait()
        account = {"email": EMAIL, "password": PASSWORD, "name": "Alice"}
        self.call("POST", "/api/auth/sign-up/email", account)
        self.call("POST", "/api/auth/sign-in/email", account)
        self.sign_in()
        self.call("POST", "/_agpt/api/auth/user", {"marketing": False}, self.session)
        body = {"name": "e2e", "permissions": PERMISSIONS}
        key = self.call("POST", "/_agpt/api/api-keys", body, self.session)
        self.key = {"x-api-key": key["plain_text_key"]}

    def sign_in(self) -> None:
        """A fresh session token (they last a few minutes)."""
        self.session = {
            "authorization": "Bearer " + self.call("GET", "/api/auth/token")["token"],
        }

    def _wait(self) -> None:
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            try:
                if self.call("GET", "/_agpt/health")["status"] == "healthy":
                    return
            except (OSError, RuntimeError, KeyError, TypeError):
                pass
            time.sleep(1)
        raise RuntimeError("AutoGPT did not start:\n" + self.logs()[-3000:])

    def __exit__(self, *exc: object) -> None:
        subprocess.run(["docker", "rm", "-fv", self.name], capture_output=True, check=False)

    def logs(self) -> str:
        return docker("logs", self.name)

    def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
        timeout: float = 60,
    ) -> Any:
        """The JSON (or text) answer of the API; raises on an error status."""
        request = urllib.request.Request(
            self.url + path,
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"content-type": "application/json", "origin": ORIGIN, **(headers or {})},
        )
        try:
            with self.opener.open(request, timeout=timeout) as response:
                text = response.read().decode()
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"{method} {path}: {error.code} {error.read().decode()}") from error
        return json.loads(text) if text.startswith(("{", "[")) else text

    def v2(self, method: str, path: str, body: Any = None) -> Any:
        return self.call(method, "/_agpt/api/v2" + path, body, self.key)

    # --- what a person does in the interface -------------------------------------

    def credential(self, token: str, provider: str = "openai") -> dict[str, str]:
        """An ``openai`` or ``anthropic`` credential whose key is the gateway token."""
        body = {"type": "api_key", "provider": provider, "title": "undenia", "api_key": token}
        made = self.v2("POST", "/integrations/credentials", body)
        return {"id": made["id"], "provider": provider, "type": "api_key", "title": "undenia"}

    def mcp_credential(self, server_url: str, token: str) -> dict[str, str]:
        """The token that the MCP Tool block sends to ``server_url``."""
        self.sign_in()
        body = {"server_url": server_url, "token": token}
        made = self.call("POST", "/_agpt/api/mcp/token", body, self.session)
        return {k: made[k] for k in ("id", "provider", "type", "title")}

    def mcp_tools(self, server_url: str) -> list[dict[str, Any]]:
        """The tools the MCP Tool block offers for ``server_url``."""
        self.sign_in()
        body = {"server_url": server_url}
        found = self.call("POST", "/_agpt/api/mcp/discover-tools", body, self.session)
        return list(found["tools"])

    def agent(self, block: str, inputs: dict[str, Any], output: str) -> str:
        """An agent of one block, whose ``output`` is the output of the agent."""
        nodes = [
            {"id": "block", "block_id": block, "input_default": inputs},
            {"id": "out", "block_id": OUTPUT, "input_default": {"name": "answer"}},
        ]
        link = {"id": "link", "source_id": "block", "sink_id": "out"}
        links = [{**link, "source_name": output, "sink_name": "value"}]
        graph = self.v2("POST", "/graphs", {"name": "agent", "nodes": nodes, "links": links})
        return str(self.v2("GET", f"/graphs/{graph['id']}/library-agent")["id"])

    def ask_block(self, model: str, credential: dict[str, str], prompt: str) -> str:
        """Runs an agent with an AI Text Generator block."""
        inputs = {"prompt": prompt, "model": model, "retry": 1, "credentials": credential}
        return self.run(self.agent(AI_TEXT, inputs, "response"))

    def call_tool(
        self, server_url: str, credential: dict[str, str], tool: dict[str, Any], note: str
    ) -> str:
        """Runs an agent with an MCP Tool block."""
        inputs = {
            "server_url": server_url,
            "selected_tool": tool["name"],
            "tool_input_schema": tool["input_schema"],
            "tool_arguments": {"note": note},
            "credentials": credential,
        }
        return self.run(self.agent(MCP_TOOL, inputs, "result"))

    def run(self, agent: str, timeout: float = 90) -> str:
        """Runs an agent to its end; its output, or an error with what failed."""
        run = self.v2("POST", f"/library/agents/{agent}/runs", {"inputs": {}})
        deadline = time.monotonic() + timeout
        while run["status"] not in ("COMPLETED", "FAILED", "TERMINATED"):
            if time.monotonic() > deadline:
                raise TimeoutError(f"run still {run['status']}")
            time.sleep(0.5)
            run = self.v2("GET", f"/runs/{run['id']}")
        answers = (run.get("outputs") or {}).get("answer")
        if run["status"] != "COMPLETED" or not answers:
            raise RuntimeError(f"run {run['status']}: {json.dumps(run)[:2000]}")
        return str(answers[0])

    def chat(self, message: str) -> str:
        """Everything the chat streams back for ``message``."""
        self.sign_in()
        chat = self.call("POST", "/_agpt/api/chat/sessions", {}, self.session)
        path = f"/_agpt/api/chat/sessions/{chat['id']}/stream"
        return str(self.call("POST", path, {"message": message}, self.session, timeout=120))


def environment(gateway_url: str, token: str) -> dict[str, str]:
    """The shipped ``config/autogpt.env``, with the gateway and the token of the test."""
    env = {}
    for line in (ROOT / "config" / "autogpt.env").read_text().splitlines():
        if line and not line.startswith("#"):
            name, value = line.split("=", 1)
            env[name] = value.replace("https://gateway.example.com", gateway_url)
    # The gateway is on a private address in the test (see the guide).
    trusted = {"TRUST_ENDPOINTS_FOR_REQUESTS": json.dumps([gateway_url])}
    return {**env, "CHAT_API_KEY": token, **trusted}
