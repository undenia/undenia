"""
title: Undenia
description: Tamper-evident evidence of model answers and tool calls, by hash, never content.
author: The Undenia Authors
author_url: https://github.com/undenia/undenia
version: 0.1.0
license: Apache-2.0
SPDX-License-Identifier: Apache-2.0
required_open_webui_version: 0.11.4
requirements: undenia>=0.2.0
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Iterator, Mapping
from typing import Any

from pydantic import BaseModel, Field
from undenia.client import Client, content_sha256

log = logging.getLogger(__name__)

SERVER = "open-webui:local"
MCP = "server:mcp:"
MAX_LABEL_BYTES = 256
MAX_REMEMBERED = 10_000


def label(value: object) -> str:
    """A short identifier, never content."""
    text = value if isinstance(value, str) else ""
    return text.encode("utf-8", "replace")[:MAX_LABEL_BYTES].decode("utf-8", "ignore")


def count(usage: Mapping[str, Any], *names: str) -> int:
    for name in names:
        value = usage.get(name)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
    return 0


def parsed(arguments: object) -> object:
    """Arguments as a JSON value: a model may write the same call with other spaces."""
    if not isinstance(arguments, str):
        return arguments
    try:
        return json.loads(arguments)
    except ValueError:
        return arguments


def digest(value: object) -> str:
    """SHA-256 of the canonical JSON of ``value``, or of its text when it is not JSON."""
    try:
        return content_sha256(value)
    except (TypeError, ValueError):
        return content_sha256(json.dumps(value, sort_keys=True, default=str))


def tool_calls(output: object) -> Iterator[tuple[dict[str, Any], dict[str, Any] | None]]:
    """Each tool call of an answer, with its result when it has one."""
    items = [i for i in output if isinstance(i, dict)] if isinstance(output, list) else []
    results = {i.get("call_id"): i for i in items if i.get("type") == "function_call_output"}
    for item in items:
        if item.get("type") == "function_call":
            yield item, results.get(item.get("call_id"))


def toolkit_of(call: Mapping[str, Any], tool_ids: object) -> str:
    """The toolkit a tool belongs to, or ``server:mcp:<id>`` for an MCP server.

    Open WebUI names the toolkit of its own tools on the call. The tools of an
    MCP server are only recognizable by their name, ``<server id>_<tool>``.
    """
    if call.get("tool_id"):
        return label(call["tool_id"])
    name, found = label(call.get("name")), ""
    for tool_id in tool_ids if isinstance(tool_ids, list) else []:
        if isinstance(tool_id, str) and tool_id.startswith(MCP):
            prefix = re.sub(r"[^a-zA-Z0-9_-]", "_", tool_id.removeprefix(MCP)) + "_"
            if name.startswith(prefix) and len(tool_id) > len(found):
                found = tool_id
    return label(found)


class Filter:
    """Declares each exchange to Undenia. Never changes a message, never raises."""

    class Valves(BaseModel):
        priority: int = Field(
            default=1000, description="High, so that Undenia sees messages after the other filters."
        )
        endpoint: str = Field(
            default="",
            description="https:// address of undenia-gateway, or unix:// socket of the sensor. "
            "Empty: the UNDENIA_ENDPOINT variable, then the local sensor.",
        )
        token: str = Field(
            default="",
            description="Gateway token. Empty: the UNDENIA_TOKEN variable.",
            json_schema_extra={"input": {"type": "password"}},
        )
        agent_id: str = Field(default="open-webui", description="Name of this installation.")
        record_user: bool = Field(
            default=False, description="Record the SHA-256 of the user's identifier."
        )

    def __init__(self) -> None:
        self.valves = self.Valves()
        self._lock = threading.Lock()
        self._client: Client | None = None
        self._settings: tuple[str, str, str] | None = None
        self._seen: OrderedDict[str, None] = OrderedDict()

    # -- Open WebUI hooks ------------------------------------------------------------

    async def inlet(
        self,
        body: dict[str, Any],
        __user__: dict[str, Any] | None = None,
        __metadata__: dict[str, Any] | None = None,
        __model__: dict[str, Any] | None = None,
        __request__: Any = None,
    ) -> dict[str, Any]:
        """The message on its way to the model: ``llm.request``."""
        try:
            state = {
                "request_id": f"owui-{uuid.uuid4().hex}",
                "started": time.monotonic(),
                "model_calls": 0,
            }
            if __request__ is not None:
                __request__.state.undenia = state
            sent = {k: body[k] for k in ("messages", "tools", "params") if body.get(k)}
            data = self._common(state["request_id"], body, __model__, __metadata__, __user__)
            data.update(tokens_in=0, tokens_out=0, body_sha256=digest(sent))
            self._emit("llm.request", data)
        except Exception as exc:
            self._failed(exc)
        return body

    async def request(self, body: dict[str, Any], __request__: Any = None) -> dict[str, Any]:
        """Before each call to the provider: an answer that uses tools takes several."""
        state = getattr(getattr(__request__, "state", None), "undenia", None)
        if isinstance(state, dict):
            state["model_calls"] += 1
        return body

    async def outlet(
        self,
        body: dict[str, Any],
        __user__: dict[str, Any] | None = None,
        __metadata__: dict[str, Any] | None = None,
        __model__: dict[str, Any] | None = None,
        __request__: Any = None,
    ) -> dict[str, Any]:
        """The finished answer: its tool calls, then ``llm.response``."""
        try:
            state = getattr(getattr(__request__, "state", None), "undenia", None) or {}
            request_id = state.get("request_id") or f"owui-{uuid.uuid4().hex}"
            common = self._common(request_id, body, __model__, __metadata__, __user__)
            if not state:
                common["request_missing"] = True
            messages = body.get("messages") or [{}]
            answer = messages[-1] if messages[-1].get("role") == "assistant" else {}
            tool_ids = (__metadata__ or {}).get("tool_ids")
            for call, result in tool_calls(answer.get("output")):
                self._tool(common, call, result, toolkit_of(call, tool_ids))
            usage = answer.get("usage") or (answer.get("info") or {}).get("usage") or {}
            data = {
                **common,
                "tokens_in": count(usage, "input_tokens", "prompt_tokens", "prompt_eval_count"),
                "tokens_out": count(usage, "output_tokens", "completion_tokens", "eval_count"),
                "body_sha256": digest({k: answer.get(k) for k in ("content", "output")}),
            }
            if isinstance(answer.get("finish_reason"), str):
                data["finish_reasons"] = [label(answer["finish_reason"])]
            if "started" in state:
                data["duration_ms"] = int((time.monotonic() - state["started"]) * 1000)
            if state.get("model_calls"):
                data["model_calls"] = state["model_calls"]
            self._emit("llm.response", data)
        except Exception as exc:
            self._failed(exc)
        return body

    # -- events ----------------------------------------------------------------------

    def _common(
        self,
        request_id: object,
        body: Mapping[str, Any],
        model: Mapping[str, Any] | None,
        metadata: Mapping[str, Any] | None,
        user: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        model, metadata = model or {}, metadata or {}
        info = model.get("info") or {}
        chosen = label(body.get("model")) or "unknown"
        data: dict[str, Any] = {
            "provider": label(model.get("owned_by")) or "open-webui",
            # A workspace model ("invoice helper") is a prompt and tools on a base model.
            "model": label(info.get("base_model_id")) or chosen,
            "request_id": request_id,
            "via": {"name": "open-webui"},
        }
        if data["model"] != chosen:
            data["workspace_model"] = chosen
        chat = label(metadata.get("chat_id") or body.get("chat_id"))
        if chat and not chat.startswith("local"):
            data["conversation_id"] = chat
        if self.valves.record_user and user and user.get("id"):
            data["user_sha256"] = content_sha256(str(user["id"]))
        return data

    def _tool(
        self,
        common: Mapping[str, Any],
        call: Mapping[str, Any],
        result: Mapping[str, Any] | None,
        toolkit: str,
    ) -> None:
        call_id = label(call.get("call_id")) or f"owui-{uuid.uuid4().hex}"
        data = {k: v for k, v in common.items() if k not in ("provider", "model")}
        data.update(
            server=toolkit if toolkit.startswith("server:") else SERVER,
            tool=label(call.get("name")) or "unknown",
            call_id=call_id,
            args_sha256=digest(parsed(call.get("arguments"))),
        )
        if toolkit:
            data["toolkit"] = toolkit
        if isinstance(call.get("duration"), (int, float)):
            data["duration_ms"] = int(call["duration"] * 1000)
        # An answer that stopped for an approval comes back with its earlier calls.
        chat = data.get("conversation_id", data["request_id"])
        if self._first_time(f"call {chat} {call_id}"):
            self._emit("mcp.call", data)
        if result is not None and self._first_time(f"result {chat} {call_id}"):
            data["result_sha256"] = digest(result.get("output"))
            if result.get("status") in ("failed", "incomplete", "error"):
                data.update(status="error", error="tool_failed")
            self._emit("mcp.result", data)

    def _first_time(self, key: str) -> bool:
        with self._lock:
            if key in self._seen:
                return False
            self._seen[key] = None
            while len(self._seen) > MAX_REMEMBERED:
                self._seen.popitem(last=False)
        return True

    # -- sending ---------------------------------------------------------------------

    def _emit(self, kind: str, data: dict[str, Any]) -> None:
        """Queue an event; a background thread sends it."""
        v = self.valves
        settings = (v.endpoint.strip(), v.token.strip(), v.agent_id.strip() or "open-webui")
        with self._lock:
            old = None
            if self._client is None or settings != self._settings:
                endpoint, token, agent = settings
                old, self._client = (
                    self._client,
                    Client(endpoint or None, token=token or None, agent_id=agent),
                )
                self._settings = settings
            client = self._client
        if old is not None:
            threading.Thread(target=old.close, daemon=True).start()
        stats = client.stats
        dropped = stats.dropped_queue_full + stats.dropped_after_retries + stats.rejected
        if dropped:
            # Chained with the event: a reader sees that earlier events were lost.
            data["connector_dropped"] = dropped
        client.emit(kind, data)

    def _failed(self, exc: Exception) -> None:
        """A failure here never reaches the chat; the log gets its type only."""
        log.warning("Undenia filter: %s", type(exc).__name__)
