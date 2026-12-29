# SPDX-License-Identifier: Apache-2.0
"""A real Flowise (official image) with PostgreSQL, driven through its API.

Creates the administrator, the credential that holds the gateway token, the
runtime variable and the flows, then runs them like an application would
(``POST /api/v1/prediction/<id>``).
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
REPOSITORY = "flowiseai/flowise"
POSTGRES = (
    "postgres:17-alpine@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325"
)
EMAIL, PASSWORD = "alice.canary@example.com", "Canary-Password-1!"
VARIABLE = "UNDENIA_GATEWAY_TOKEN"


def image(which: str) -> str:
    """The image for ``lowest`` or ``tested`` (pinned by digest), or the ``latest`` tag."""
    for line in (ROOT / "e2e" / "flowise-versions.txt").read_text().splitlines():
        if line.startswith(f"{which} "):
            _, version, digest = line.split()
            return f"{REPOSITORY}:{version}@{digest}"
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


class Flowise:
    """One Flowise and its database, on loopback. Use as a context manager."""

    def __init__(self, ref: str, env: dict[str, str]) -> None:
        self.ref = ref
        self.port, self.db_port = harness.free_port(), harness.free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.name = f"undenia-flowise-{os.getpid()}-{self.port}"
        self.env = {
            "PORT": str(self.port),
            "DATABASE_TYPE": "postgres",
            "DATABASE_HOST": "127.0.0.1",
            "DATABASE_PORT": str(self.db_port),
            "DATABASE_USER": "postgres",
            "DATABASE_PASSWORD": "postgres",
            "DATABASE_NAME": "postgres",
            "DISABLE_FLOWISE_TELEMETRY": "true",
            # The gateway is on a private address in the test (see the guide).
            "HTTP_SECURITY_CHECK": "false",
            **env,
        }
        jar = urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        self.opener = urllib.request.build_opener(jar)
        self.nodes: dict[str, dict[str, Any]] = {}

    def _run(self, name: str, ref: str, env: dict[str, str], *args: str) -> None:
        names = [a for k in env for a in ("-e", k)]
        docker("run", "-d", "--name", name, "--network", "host", *names, *args, ref, env=env)

    def __enter__(self) -> Flowise:
        db = {
            "POSTGRES_PASSWORD": "postgres",
            "PGPORT": str(self.db_port),
        }
        self._run(f"{self.name}-db", POSTGRES, db)
        self._wait(lambda: docker("exec", f"{self.name}-db", "pg_isready", "-h", "127.0.0.1"))
        self._run(self.name, self.ref, self.env)
        self._wait(lambda: self.opener.open(f"{self.url}/api/v1/ping", timeout=2).read())
        user = {"name": "Alice", "email": EMAIL, "credential": PASSWORD}
        self.call("POST", "/account/register", {"user": user})
        self.call("POST", "/auth/login", {"email": EMAIL, "password": PASSWORD})
        self.nodes = {n["name"]: n for n in self.call("GET", "/nodes")}
        self.call("POST", "/variables", {"name": VARIABLE, "type": "runtime", "value": ""})
        return self

    def _wait(self, ready: Any) -> None:
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            try:
                ready()
            except (OSError, subprocess.CalledProcessError):
                time.sleep(0.5)
            else:
                return
        raise RuntimeError("Flowise did not start:\n" + self.logs()[-3000:])

    def __exit__(self, *exc: object) -> None:
        for name in (self.name, f"{self.name}-db"):
            subprocess.run(["docker", "rm", "-fv", name], capture_output=True, check=False)

    def logs(self) -> str:
        return docker("logs", self.name)

    def call(self, method: str, path: str, body: Any = None, timeout: float = 60) -> Any:
        """The JSON answer of the API; raises on an error status."""
        request = urllib.request.Request(
            f"{self.url}/api/v1{path}",
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"content-type": "application/json", "x-request-from": "internal"},
        )
        try:
            with self.opener.open(request, timeout=timeout) as response:
                text = response.read().decode()
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"{method} {path}: {error.code} {error.read().decode()}") from error
        return json.loads(text) if text.startswith(("{", "[")) else text

    # --- what a person does in the interface -------------------------------------

    def credential(self, token: str, provider: str = "openAI") -> str:
        """An OpenAI (or ``anthropic``) credential whose key is the gateway token."""
        body = {
            "name": "undenia-gateway",
            "credentialName": f"{provider}Api",
            "plainDataObj": {f"{provider}ApiKey": token},
        }
        return str(self.call("POST", "/credentials", body)["id"])

    def node(self, node_id: str, name: str, inputs: dict[str, Any], **extra: Any) -> dict[str, Any]:
        """A node of a flow, as the editor saves it."""
        source = self.nodes[name]
        defaults = {i["name"]: i.get("default", "") for i in source["inputs"]}
        output = {"id": f"{node_id}-output-{name}", "name": name, "label": name, "type": name}
        data = {
            **{k: v for k, v in source.items() if k != "inputs"},
            "id": node_id,
            "inputs": {**defaults, **inputs},
            "inputParams": source["inputs"],
            "inputAnchors": [],
            "outputAnchors": [output],
            "outputs": {},
            **extra,
        }
        kind = "agentFlow" if source["category"] == "Agent Flows" else "customNode"
        return {"id": node_id, "type": kind, "position": {"x": 0, "y": 0}, "data": data}

    def flow(self, name: str, kind: str, nodes: list[dict[str, Any]], links: list[str]) -> str:
        """Saves a flow; ``links`` are ``source>target``."""
        edges = []
        for link in links:
            source, target = link.split(">")
            edges.append(
                {
                    "id": link,
                    "source": source,
                    "target": target,
                    "sourceHandle": f"{source}-output",
                    "targetHandle": f"{target}-input",
                    "type": "agentFlow" if kind == "AGENTFLOW" else "buttonedge",
                }
            )
        data = json.dumps({"nodes": nodes, "edges": edges})
        body = {"name": name, "flowData": data, "type": kind, "deployed": True}
        return str(self.call("POST", "/chatflows", body)["id"])

    def chatflow(self, model: dict[str, Any], credential: str, mcp: str, actions: list[str]) -> str:
        """Chatflow: a Tool Agent with a chat model and the Custom MCP node."""
        nodes = [
            self.node("model_0", "chatOpenAI", model, credential=credential),
            self.node("memory_0", "bufferMemory", {"memoryKey": "chat_history"}),
            self.node("mcp_0", "customMCP", {"mcpServerConfig": mcp, "mcpActions": actions}),
            self.node(
                "agent_0",
                "toolAgent",
                {
                    "tools": ["{{mcp_0.data.instance}}"],
                    "memory": "{{memory_0.data.instance}}",
                    "model": "{{model_0.data.instance}}",
                },
            ),
        ]
        links = ["model_0>agent_0", "memory_0>agent_0", "mcp_0>agent_0"]
        return self.flow("chatflow", "CHATFLOW", nodes, links)

    def agentflow(
        self,
        model: dict[str, Any],
        credential: str,
        mcp: str = "",
        actions: list[str] | None = None,
        node: str = "chatOpenAI",
    ) -> str:
        """Agentflow V2: Start, then an Agent with the same model and tools."""
        tools = [
            {
                "agentSelectedTool": "customMCP",
                "agentSelectedToolRequiresHumanInput": "",
                "agentSelectedToolConfig": {
                    "agentSelectedTool": "customMCP",
                    "mcpServerConfig": mcp,
                    "mcpActions": actions,
                },
            }
        ]
        agent = {
            "agentModel": node,
            "agentModelConfig": {
                "agentModel": node,
                "FLOWISE_CREDENTIAL_ID": credential,
                "credential": credential,
                **model,
            },
            "agentTools": tools if mcp else [],
        }
        nodes = [
            self.node("startAgentflow_0", "startAgentflow", {}),
            self.node("agentAgentflow_0", "agentAgentflow", agent),
        ]
        links = ["startAgentflow_0>agentAgentflow_0"]
        return self.flow("agentflow", "AGENTFLOW", nodes, links)

    def ask(self, flow: str, question: str, timeout: float = 60) -> str:
        """The answer of a flow; raises when it fails."""
        body = {"question": question, "streaming": False}
        return str(self.call("POST", f"/prediction/{flow}", body, timeout)["text"])


def environment(gateway_url: str, token: str) -> dict[str, str]:
    """The shipped ``config/flowise.env``, with the gateway and the token of the test."""
    env = {}
    for line in (ROOT / "config" / "flowise.env").read_text().splitlines():
        if line and not line.startswith("#"):
            name, value = line.split("=", 1)
            env[name] = value.replace("https://gateway.example.com", gateway_url)
    return {**env, VARIABLE: token}


def mcp_config(gateway_url: str) -> str:
    """The shipped ``config/mcp.json``, with the address of the gateway of the test."""
    text = (ROOT / "config" / "mcp.json").read_text()
    assert "https://gateway.example.com" in text
    return text.replace("https://gateway.example.com", gateway_url)
