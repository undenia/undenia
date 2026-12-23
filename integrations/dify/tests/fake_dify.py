# SPDX-License-Identifier: Apache-2.0
"""A fake of the parts of Dify's console API that ``configure_dify.py`` uses.

Request and response shapes follow Dify's controllers (1.10 to 1.21); the
Docker Compose run checks the script against a real Dify in CI. Sessions are
cookies, changes need the ``X-CSRF-Token`` header, as in Dify.
"""

from __future__ import annotations

import base64
import json
import threading
import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

PROVIDER = "langgenius/openai_api_compatible/openai_api_compatible"
CRED_PATH = f"/console/api/workspaces/current/model-providers/{PROVIDER}/models/credentials"


@dataclass
class State:
    email: str = "admin@example.com"
    password: str = "Passw0rd-test"
    setup_done: bool = True
    base64_password: bool = True
    plugins: dict[str, str] = field(default_factory=dict)
    install_status: list[str] = field(default_factory=lambda: ["running", "success"])
    install_message: str = ""
    credentials: dict[str, dict[str, Any]] = field(default_factory=dict)
    current: dict[str, str] = field(default_factory=dict)
    default_model: dict[str, Any] | None = None
    mcp: dict[str, dict[str, Any]] = field(default_factory=dict)
    mcp_tools: list[str] = field(default_factory=lambda: ["echo", "explode"])
    mcp_auth: dict[str, Any] = field(default_factory=lambda: {"result": "success"})
    trace_configs: dict[str, dict[str, Any]] = field(default_factory=dict)
    trace: dict[str, dict[str, Any]] = field(default_factory=dict)
    trace_supported: bool = True
    other_providers: list[dict[str, Any]] = field(default_factory=list)
    calls: list[tuple[str, str, Any]] = field(default_factory=list)
    echo_errors: bool = False
    fail: dict[str, int] = field(default_factory=dict)
    no_cookie: bool = False


class Handler(BaseHTTPRequestHandler):
    state: State

    def log_message(self, *args: Any) -> None:
        return

    # --- plumbing -----------------------------------------------------------

    def _send(self, status: int, body: object, cookies: list[str] | None = None) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        for cookie in cookies or []:
            self.send_header("set-cookie", cookie)
        self.end_headers()
        self.wfile.write(raw)

    def _error(self, status: int, code: str, message: str, body: Any = None) -> None:
        if self.state.echo_errors and body is not None:
            message = f"{message}: {json.dumps(body)}"
        self._send(status, {"code": code, "message": message, "status": status})

    def _cookies(self) -> dict[str, str]:
        out = {}
        for part in (self.headers.get("cookie") or "").split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                out[k] = v
        return out

    def _authed(self, method: str) -> bool:
        cookies = self._cookies()
        if cookies.get("access_token") != "session-ok":
            self._error(401, "unauthorized", "login required")
            return False
        if method != "GET" and self.headers.get("x-csrf-token") != cookies.get("csrf_token"):
            self._error(401, "unauthorized", "CSRF token is missing or invalid")
            return False
        return True

    def _body(self) -> Any:
        length = int(self.headers.get("content-length", "0"))
        return json.loads(self.rfile.read(length) or b"null")

    def do_GET(self) -> None:
        self._route("GET")

    def do_POST(self) -> None:
        self._route("POST")

    def do_PUT(self) -> None:
        self._route("PUT")

    def do_PATCH(self) -> None:
        self._route("PATCH")

    # --- routes ---------------------------------------------------------------

    def _route(self, method: str) -> None:
        s = self.state
        url = urllib.parse.urlsplit(self.path)
        path, query = url.path, dict(urllib.parse.parse_qsl(url.query))
        body: Any = self._body() if method != "GET" else {}
        s.calls.append((method, path, body))
        status = s.fail.get(f"{method} {path}")
        if status:
            self._error(status, "server_error", "failure injected", body)
            return
        if path == "/console/api/setup":
            if method == "GET":
                self._send(200, {"step": "finished" if s.setup_done else "not_started"})
            else:
                s.setup_done = True
                s.email, s.password = body["email"], body["password"]
                self._send(201, {"result": "success"})
            return
        if path == "/console/api/login":
            given = body.get("password", "")
            if s.base64_password:
                try:
                    given = base64.b64decode(given, validate=True).decode()
                except ValueError:
                    self._error(401, "authentication_failed", "Invalid encrypted data", body)
                    return
            if body.get("email") != s.email or given != s.password:
                self._error(401, "authentication_failed", "Invalid email or password", body)
                return
            cookies = (
                []
                if s.no_cookie
                else [
                    "access_token=session-ok; Path=/; HttpOnly",
                    "csrf_token=csrf-123; Path=/",
                ]
            )
            self._send(200, {"result": "success"}, cookies)
            return
        if not self._authed(method):
            return
        self._workspace(method, path, query, body)

    def _workspace(self, method: str, path: str, query: dict[str, str], body: Any) -> None:
        s = self.state
        ws = "/console/api/workspaces/current"
        if path == f"{ws}/plugin/list":
            plugins = [{"plugin_id": k, "version": v} for k, v in s.plugins.items()]
            self._send(200, {"plugins": plugins, "total": len(plugins)})
        elif path == f"{ws}/plugin/install/marketplace":
            identifier = body["plugin_unique_identifiers"][0]
            s.plugins[identifier.split(":")[0]] = identifier.split(":")[1].split("@")[0]
            self._send(200, {"all_installed": False, "task_id": "task-1"})
        elif path == f"{ws}/plugin/tasks/task-1":
            status = s.install_status.pop(0) if len(s.install_status) > 1 else s.install_status[0]
            plugins = [{"status": status, "message": s.install_message}]
            self._send(200, {"task": {"status": status, "plugins": plugins}})
        elif path == CRED_PATH and method == "GET":
            model = query.get("model", "")
            creds = [
                {"credential_id": cid, "credential_name": c["name"]}
                for cid, c in s.credentials.items()
                if c["model"] == model
            ]
            current = s.current.get(model)
            shown = dict(s.credentials[current]["credentials"]) if current else {}
            if "api_key" in shown:
                shown["api_key"] = "[__HIDDEN__]"
            self._send(
                200,
                {
                    "credentials": shown,
                    "current_credential_id": current,
                    "available_credentials": creds,
                    "load_balancing": {"enabled": False, "configs": []},
                },
            )
        elif path == CRED_PATH and method == "POST":
            cid = f"cred-{len(s.credentials) + 1}"
            s.credentials[cid] = {**body}
            s.current[body["model"]] = cid
            self._send(201, {"result": "success"})
        elif path == CRED_PATH and method == "PUT":
            cid = body["credential_id"]
            s.credentials[cid] = {k: v for k, v in body.items() if k != "credential_id"}
            self._send(200, {"result": "success"})
        elif path == f"{CRED_PATH}/switch":
            if s.current.get(body["model"]) == body["credential_id"]:
                self._error(400, "invalid_param", "Can't add same credential")
                return
            s.current[body["model"]] = body["credential_id"]
            self._send(200, {"result": "success"})
        elif path == f"{ws}/default-model":
            s.default_model = body["model_settings"][0]
            self._send(200, {"result": "success"})
        elif path == f"{ws}/model-providers":
            ours = []
            if s.credentials:
                ours = [{"provider": PROVIDER, "custom_configuration": {"status": "no-configure"}}]
            self._send(200, {"data": ours + s.other_providers})
        elif path == f"{ws}/model-providers/{PROVIDER}/models":
            models = sorted({c["model"] for c in s.credentials.values()})
            self._send(200, {"data": [{"model": m, "model_type": "llm"} for m in models]})
        elif path == f"{ws}/tool-providers" and query.get("type") == "mcp":
            builtin = {"id": "time", "type": "builtin", "name": "time"}
            self._send(200, [builtin] + [self._mcp_view(p) for p in s.mcp.values()])
        elif path == f"{ws}/tool-provider/mcp" and method == "POST":
            if any(p["server_identifier"] == body["server_identifier"] for p in s.mcp.values()):
                self._error(400, "invalid_param", "server identifier already exists")
                return
            pid = f"mcp-{len(s.mcp) + 1}"
            s.mcp[pid] = {**body, "id": pid}
            self._send(200, self._mcp_view(s.mcp[pid]))
        elif path == f"{ws}/tool-provider/mcp" and method == "PUT":
            s.mcp[body["provider_id"]] = {**body, "id": body["provider_id"], "authed": False}
            self._send(200, {"result": "success"})
        elif path == f"{ws}/tool-provider/mcp/auth":
            pid = body["provider_id"]
            if s.mcp_auth.get("result") == "success":
                s.mcp[pid]["authed"] = True
            self._send(200, s.mcp_auth)
        elif path.startswith(f"{ws}/tool-provider/mcp/update/"):
            pid = path.rsplit("/", 1)[1]
            if not s.mcp[pid].get("authed"):
                self._error(400, "invalid_param", "Please auth the tool first")
                return
            view = self._mcp_view(s.mcp[pid])
            view["tools"] = [{"name": t} for t in s.mcp_tools]
            self._send(200, view)
        elif path.endswith("/trace-config"):
            app = path.split("/")[4]
            if not s.trace_supported:
                self._error(400, "invalid_tracing_provider", "Unsupported tracing provider")
            elif method == "POST" and app in s.trace_configs:
                self._error(400, "trace_config_is_exist", "Trace config is exist")
            else:
                s.trace_configs[app] = body
                self._send(201 if method == "POST" else 200, {"result": "success"})
        elif path.endswith("/trace"):
            s.trace[path.split("/")[4]] = body
            self._send(200, {"result": "success"})
        else:
            self._error(404, "not_found", f"no route {method} {path}")

    @staticmethod
    def _mcp_view(provider: dict[str, Any]) -> dict[str, Any]:
        url = urllib.parse.urlsplit(provider["server_url"])
        masked = (
            url._replace(path="/******").geturl() if url.path not in {"", "/"} else url.geturl()
        )
        return {
            "id": provider["id"],
            "type": "mcp",
            "server_identifier": provider["server_identifier"],
            "server_url": masked,
            "name": provider["name"],
            "masked_headers": dict.fromkeys(provider.get("headers") or {}, "Be********56"),
        }


@contextmanager
def serve(state: State) -> Iterator[str]:
    handler = type("BoundHandler", (Handler,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
