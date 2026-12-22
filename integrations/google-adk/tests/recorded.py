# SPDX-License-Identifier: Apache-2.0
"""Replay recorded ADK callback arguments (``tests/fixtures/adk-*.json``) through the plugin."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from google_adk_undenia import UndeniaPlugin

FIXTURES = Path(__file__).parent / "fixtures"
VERSIONS = sorted(p.stem.removeprefix("adk-") for p in FIXTURES.glob("adk-*.json"))


def load(version: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / f"adk-{version}.json").read_text("utf-8"))
    return data


def records(version: str, scenario: str | None = None) -> list[dict[str, Any]]:
    out = load(version)["records"]
    return [r for r in out if scenario is None or r["scenario"] == scenario]


class RecordedContext(dict[str, Any]):
    """A recorded callback context; the mapping reads it like the real object."""


def recorded_tool(info: dict[str, Any]) -> object:
    cls = type(info["class"], (), {})
    tool = cls()
    tool.name = info["name"]
    tool.is_long_running = info.get("is_long_running", False)
    return tool


def recorded_error(info: dict[str, Any]) -> BaseException:
    if info["class"] == "CancelledError":
        return asyncio.CancelledError(info.get("message", ""))
    cls = type(info["class"], (Exception,), {})
    error: BaseException = cls(info.get("message", ""))
    for attr in ("code", "status"):
        if attr in info:
            setattr(error, attr, info[attr])
    return error


async def replay(plugin: UndeniaPlugin, recs: list[dict[str, Any]]) -> None:
    for r in recs:
        cb = r["callback"]
        ctx = RecordedContext(r.get("context") or {})
        if cb == "before_model":
            await plugin.before_model_callback(callback_context=ctx, llm_request=r["llm_request"])
        elif cb == "after_model":
            await plugin.after_model_callback(callback_context=ctx, llm_response=r["llm_response"])
        elif cb == "on_model_error":
            await plugin.on_model_error_callback(
                callback_context=ctx, llm_request=r["llm_request"], error=recorded_error(r["error"])
            )
        elif cb == "before_tool":
            await plugin.before_tool_callback(
                tool=recorded_tool(r["tool"]), tool_args=r["tool_args"], tool_context=ctx
            )
        elif cb == "after_tool":
            await plugin.after_tool_callback(
                tool=recorded_tool(r["tool"]),
                tool_args=r["tool_args"],
                tool_context=ctx,
                result=r["result"],
            )
        elif cb == "on_tool_error":
            await plugin.on_tool_error_callback(
                tool=recorded_tool(r["tool"]),
                tool_args=r["tool_args"],
                tool_context=ctx,
                error=recorded_error(r["error"]),
            )
