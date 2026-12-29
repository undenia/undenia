# SPDX-License-Identifier: Apache-2.0
"""The official Bifrost image on loopback, with ``examples/config.json``.

The configuration is used as shipped, except for what a test on one machine
has to change: the addresses of the provider and of the MCP server, and the
price list, which Bifrost otherwise downloads from getbifrost.ai when it starts.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from harness import free_port

HERE = Path(__file__).resolve().parent
IMAGE = "docker.io/maximhq/bifrost"


def image(version: str) -> str:
    """Image of ``lowest``, ``tested`` (pinned by digest) or ``latest``."""
    for line in (HERE / "bifrost-versions.txt").read_text().splitlines():
        if line.startswith(f"{version} "):
            _, number, digest = line.split()
            return f"{IMAGE}:v{number}@{digest}"
    if version == "latest":
        return f"{IMAGE}:latest"
    raise ValueError(f"unknown version: {version}")


class Bifrost:
    """One container. Use as a context manager."""

    def __init__(
        self, ref: str, provider_url: str, mcp_url: str, env: dict[str, str], key: str
    ) -> None:
        self.ref, self.env, self.key = ref, env, key
        self.port = free_port()
        self.name = f"undenia-bifrost-{self.port}"
        self.url = f"http://127.0.0.1:{self.port}"
        self.work = Path(tempfile.mkdtemp(prefix="undenia-bifrost-app-"))
        self.work.chmod(0o777)  # the image runs as another user
        config = json.loads((HERE.parent / "examples" / "config.json").read_text())
        network = {"base_url": provider_url, "max_retries": 0}
        config["providers"]["openai"]["network_config"] = network
        config["mcp"]["client_configs"][0]["connection_string"] = mcp_url
        empty = "file:///app/data/empty.json"
        names = ("pricing_url", "model_parameters_url", "mcp_library_url")
        config["framework"] = {"pricing": dict.fromkeys(names, empty)}
        (self.work / "empty.json").write_text("{}")
        (self.work / "config.json").write_text(json.dumps(config))

    def __enter__(self) -> Bifrost:
        env = {**self.env, "SUPPORT_BOT_KEY": self.key, "APP_HOST": "127.0.0.1"}
        env["APP_PORT"] = str(self.port)
        flags = [x for k, v in env.items() for x in ("-e", f"{k}={v}")]
        cmd = ["docker", "run", "-d", "--name", self.name, "--network", "host"]
        cmd += ["-v", f"{self.work}:/app/data", *flags, self.ref]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                urllib.request.urlopen(f"{self.url}/health", timeout=2).read()
            except OSError:
                time.sleep(0.3)
            else:
                return self
        logs = self.logs()
        self.stop()
        raise RuntimeError(f"Bifrost did not start:\n{logs[-3000:]}")

    def logs(self) -> str:
        out = subprocess.run(
            ["docker", "logs", self.name], capture_output=True, text=True, check=False
        )
        return out.stdout + out.stderr

    def stop(self) -> None:
        # A clean stop first: Bifrost sends its last traces.
        subprocess.run(["docker", "stop", "-t", "10", self.name], check=False, capture_output=True)
        subprocess.run(["docker", "rm", "-f", self.name], check=False, capture_output=True)

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def post(self, path: str, body: dict[str, Any], key: str | None = None) -> tuple[int, str]:
        """POST with the virtual key; ``(status, body)``."""
        headers = {
            "content-type": "application/json",
            "accept": "application/json, text/event-stream",
            "authorization": f"Bearer {key or self.key}",
        }
        req = urllib.request.Request(self.url + path, json.dumps(body).encode(), headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode()

    def chat(
        self, text: str, model: str = "gpt-e2e", stream: bool = False, key: str | None = None
    ) -> tuple[int, str]:
        body = {"model": f"openai/{model}", "messages": [{"role": "user", "content": text}]}
        return self.post("/v1/chat/completions", {**body, "stream": stream}, key)

    def tool(self, name: str, note: str) -> tuple[int, str]:
        params = {"name": f"billing-{name}", "arguments": {"note": note}}
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        return self.post("/mcp", call)
