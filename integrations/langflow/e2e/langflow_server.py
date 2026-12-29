# SPDX-License-Identifier: Apache-2.0
"""A real Langflow server on loopback, headless (``langflow run --backend-only``).

Starts Langflow with a throw-away configuration directory and SQLite
database, logs in (auto login), creates an API key, registers MCP servers and
global variables, uploads flows and runs them through the public API
(``POST /api/v1/run/<flow id>``), as a team would from a script or a CI job.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from harness import free_port

STARTUP_SECS = float(os.environ.get("LANGFLOW_STARTUP_SECS", "300"))


class LangflowError(RuntimeError):
    """Langflow answered with an error status."""

    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"HTTP {status}: {body[:500]}")
        self.status = status
        self.body = body


class Langflow:
    """One Langflow server process. Use as a context manager."""

    def __init__(self, env: dict[str, str] | None = None, binary: str | None = None) -> None:
        self.work = Path(tempfile.mkdtemp(prefix="undenia-langflow-"))
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.binary = binary or str(Path(sys.executable).with_name("langflow"))
        self.env = {
            **os.environ,
            "LANGFLOW_CONFIG_DIR": str(self.work / "config"),
            "LANGFLOW_DATABASE_URL": f"sqlite:///{self.work / 'langflow.db'}",
            "LANGFLOW_AUTO_LOGIN": "true",
            "LANGFLOW_SKIP_AUTH_AUTO_LOGIN": "true",
            "LANGFLOW_CREATE_STARTER_PROJECTS": "false",
            "DO_NOT_TRACK": "true",
            **(env or {}),
        }
        self.proc: subprocess.Popen[bytes] | None = None
        self.token = ""
        self.api_key = ""

    # --- process ---------------------------------------------------------------

    def __enter__(self) -> Langflow:
        self.log_path = self.work / "langflow.log"
        log = self.log_path.open("wb")
        self.proc = subprocess.Popen(
            [
                self.binary,
                "run",
                "--backend-only",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--workers",
                "1",
                "--no-open-browser",
            ],
            env=self.env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + STARTUP_SECS
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"langflow exited: {self.log_tail()}")
            try:
                urllib.request.urlopen(f"{self.url}/health", timeout=2).read()
                break
            except OSError:
                time.sleep(1)
        else:
            raise RuntimeError(f"langflow did not start: {self.log_tail()}")
        self._login()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)

    def cleanup(self) -> None:
        shutil.rmtree(self.work, ignore_errors=True)

    def log_tail(self, lines: int = 40) -> str:
        try:
            text = self.log_path.read_text(errors="replace")
        except OSError:
            return ""
        return "\n".join(text.splitlines()[-lines:])

    # --- API -------------------------------------------------------------------

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        api_key: bool = False,
        timeout: float = 180,
    ) -> Any:
        headers = {"content-type": "application/json", "accept": "application/json"}
        if api_key:
            headers["x-api-key"] = self.api_key
        elif self.token:
            headers["authorization"] = f"Bearer {self.token}"
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as err:
            raise LangflowError(err.code, err.read().decode(errors="replace")) from None
        return json.loads(raw) if raw else None

    def _login(self) -> None:
        # Auto login answers the access token in a cookie (``access_token_lf``).
        with urllib.request.urlopen(f"{self.url}/api/v1/auto_login", timeout=30) as resp:
            body = json.loads(resp.read() or b"{}")
            cookies = resp.headers.get_all("set-cookie") or []
        token = body.get("access_token", "")
        for c in cookies:
            name, _, rest = c.partition("=")
            if name.strip() == "access_token_lf":
                token = rest.split(";", 1)[0]
        self.token = str(token)
        self.api_key = str(
            self.request("POST", "/api/v1/api_key/", {"name": "undenia-e2e"})["api_key"]
        )

    def add_variable(self, name: str, value: str, kind: str = "Credential") -> None:
        """A global variable of the current user (``Credential`` values are encrypted)."""
        self.request(
            "POST",
            "/api/v1/variables/",
            {"name": name, "value": value, "type": kind, "default_fields": []},
        )

    def add_mcp_server(self, name: str, config: dict[str, Any]) -> None:
        """Register an MCP server (``{"url": ..., "headers": {...}}``) under ``name``."""
        self.request("POST", f"/api/v2/mcp/servers/{name}", config)

    def add_flow(self, flow: dict[str, Any]) -> str:
        """Upload a flow (as dumped by ``Graph.dump``); returns its id."""
        return str(self.request("POST", "/api/v1/flows/", flow)["id"])

    def run(self, flow_id: str, text: str, stream: bool = False) -> dict[str, Any]:
        """Run a flow once through the public API, as a client with an API key does.

        With ``stream``, Langflow streams the run's events (and model tokens);
        the result is the one of the final ``end`` event.
        """
        body: dict[str, Any] = {"input_value": text, "input_type": "chat", "output_type": "chat"}
        if not stream:
            out: dict[str, Any] = self.request(
                "POST", f"/api/v1/run/{flow_id}?stream=false", body, api_key=True
            )
            return out
        req = urllib.request.Request(
            f"{self.url}/api/v1/run/{flow_id}?stream=true",
            data=json.dumps(body).encode(),
            headers={"content-type": "application/json", "x-api-key": self.api_key},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                raw = resp.read().decode()
        except urllib.error.HTTPError as err:
            raise LangflowError(err.code, err.read().decode(errors="replace")) from None
        events = []
        for chunk in raw.split("\n\n"):
            data = chunk.strip().removeprefix("data:").strip()
            if data:
                events.append(json.loads(data))
        for event in events:
            if event.get("event") == "error":
                raise LangflowError(200, json.dumps(event.get("data")))
        ends = [e for e in events if e.get("event") == "end"]
        if not ends:
            raise LangflowError(200, f"no end event in {len(events)} events")
        result: dict[str, Any] = ends[-1].get("data", {}).get("result") or {}
        result["tokens"] = sum(1 for e in events if e.get("event") == "token")
        return result


def answer(result: dict[str, Any]) -> str:
    """The chat output text of a run result."""
    for output in result.get("outputs", []):
        for item in output.get("outputs", []):
            msg = (item.get("results") or {}).get("message") or {}
            text = msg.get("text") if isinstance(msg, dict) else None
            if isinstance(text, str):
                return text
    return ""
