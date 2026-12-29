# SPDX-License-Identifier: Apache-2.0
"""A real Open WebUI on loopback, with the filter installed as an administrator would.

``OPEN_WEBUI_BIN`` is the ``open-webui`` command of an environment where the
release under test and the ``undenia`` package are installed (see
``install_open_webui.sh``). Chats go through the same calls as the browser's.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import fakes
from harness import free_port

ROOT = Path(__file__).resolve().parents[1]
EMAIL = "alice@example.com"
PASSWORD = "canary-Password-1!"
TOOLKIT = f'''
class Tools:
    async def lookup_invoice(self, note: str) -> str:
        """Look up an invoice."""
        return "result: " + note

    async def charge_card(self, note: str) -> str:
        """Charge a card."""
        raise RuntimeError("{fakes.TOOL_ERROR} " + note)
'''


class OpenWebUI:
    """One server. Use as a context manager."""

    def __init__(self, provider_url: str, provider_key: str, mcp_url: str, ca: Path) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.work = Path(tempfile.mkdtemp(prefix="undenia-open-webui-app-"))
        self.session = ""
        self.user_id = ""
        ledger = {
            "url": mcp_url,
            "path": "",
            "type": "mcp",
            "auth_type": "none",
            "key": "",
            "config": {"enable": True, "access_grants": []},
            "info": {"id": "ledger", "name": "Ledger", "description": "Ledger"},
        }
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("UNDENIA_")},
            "DATA_DIR": str(self.work),
            "WEBUI_SECRET_KEY": uuid.uuid4().hex,
            "UNDENIA_CA_FILE": str(ca),
            "OPENAI_API_BASE_URL": provider_url,
            "OPENAI_API_KEY": provider_key,
            "TOOL_SERVER_CONNECTIONS": json.dumps([ledger]),
            # No network: nothing to download, no local embedding model.
            "ENABLE_OLLAMA_API": "False",
            "OFFLINE_MODE": "True",
            "RAG_EMBEDDING_ENGINE": "openai",
        }

    def __enter__(self) -> OpenWebUI:
        self.log = (self.work / "server.log").open("wb")
        command = [os.environ["OPEN_WEBUI_BIN"], "serve", "--host", "127.0.0.1"]
        self.proc = subprocess.Popen(
            [*command, "--port", str(self.port)],
            env=self.env,
            cwd=self.work,
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and self.proc.poll() is None:
            try:
                urllib.request.urlopen(f"{self.url}/health", timeout=2).read()
            except OSError:
                time.sleep(0.3)
            else:
                break
        else:
            raise RuntimeError(f"Open WebUI did not start:\n{self.logs()[-3000:]}")
        account = {"name": "Alice Canary", "email": EMAIL, "password": PASSWORD}
        signed = self.ok("/api/v1/auths/signup", account)
        self.session, self.user_id = signed["token"], signed["id"]
        self.ok("/api/v1/tools/create", self.plugin("billing", TOOLKIT))
        return self

    @staticmethod
    def plugin(name: str, content: str) -> dict[str, Any]:
        return {"id": name, "name": name, "content": content, "meta": {"description": name}}

    def logs(self) -> str:
        return (self.work / "server.log").read_text(errors="replace")

    def __exit__(self, *exc: object) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()

    def call(self, path: str, body: dict[str, Any] | None = None) -> tuple[int, str]:
        headers = {"content-type": "application/json", "authorization": f"Bearer {self.session}"}
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data, headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode()

    def ok(self, path: str, body: dict[str, Any] | None = None) -> Any:
        status, text = self.call(path, body)
        if status != 200:
            raise RuntimeError(f"{path}: {status} {text[:500]}")
        return json.loads(text)

    def install_filter(self, valves: dict[str, Any]) -> None:
        """Create the function, turn it on for every model, and fill its valves."""
        content = (ROOT / "undenia_filter.py").read_text()
        self.ok("/api/v1/functions/create", self.plugin("undenia", content))
        self.ok("/api/v1/functions/id/undenia/toggle", {})
        self.ok("/api/v1/functions/id/undenia/toggle/global", {})
        self.set_valves(valves)
        self.ok("/api/models")

    def set_valves(self, valves: dict[str, Any]) -> None:
        self.ok("/api/v1/functions/id/undenia/valves/update", valves)

    def api(self, text: str, model: str = "gpt-e2e", stream: bool = False) -> tuple[int, str]:
        """A call to the API, as another program makes it."""
        messages = [{"role": "user", "content": text}]
        body = {"model": model, "messages": messages, "stream": stream}
        return self.call("/api/chat/completions", body)

    def chat(self, text: str, tool_ids: list[str] | None = None) -> dict[str, Any]:
        """A message of the browser; waits for the saved answer."""
        user, answer = str(uuid.uuid4()), str(uuid.uuid4())
        question = {"id": user, "parentId": None, "childrenIds": [answer], "role": "user"}
        question["content"] = text
        blank = {"id": answer, "parentId": user, "childrenIds": [], "role": "assistant"}
        blank |= {"content": "", "model": "gpt-e2e"}
        history = {"currentId": answer, "messages": {user: question, answer: blank}}
        chat = {"title": "t", "models": ["gpt-e2e"], "history": history, "messages": []}
        chat_id = self.ok("/api/v1/chats/new", {"chat": chat})["id"]
        self.ok(
            "/api/chat/completions",
            {
                "model": "gpt-e2e",
                "messages": [{"role": "user", "content": text}],
                "stream": True,
                "chat_id": chat_id,
                "id": answer,
                "parent_id": user,
                "user_message": question,
                "session_id": "e2e",
                "tool_ids": tool_ids or [],
                "params": {"function_calling": "native"},
                "background_tasks": {},
            },
        )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            saved = self.ok(f"/api/v1/chats/{chat_id}")["chat"]["history"]["messages"][answer]
            if saved.get("done"):
                return {**saved, "chat_id": chat_id}
            time.sleep(0.2)
        raise RuntimeError("no answer was saved")
