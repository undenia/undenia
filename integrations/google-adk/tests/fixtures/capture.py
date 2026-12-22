# SPDX-License-Identifier: Apache-2.0
"""Capture the plugin callback arguments of a real Google ADK as test fixtures.

    uv run python tests/fixtures/capture.py --out tests/fixtures/adk-<version>.json

Runs ADK against the fake Gemini API (no network, no Google key) with a small
plugin that records the arguments of every model and tool callback, for five
scenarios: a model call, a streamed model call that asks for a tool, a failed
model call, a tool call and a failed tool call. Every prompt, answer, argument
and result is then replaced, so the fixtures hold no real content.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import json
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_gemini import (  # type: ignore[import-not-found]
    ANSWER_TEXT,
    FAIL_MODEL,
    FAKE_KEY,
    TOOL_ARG_VALUE,
    serve,
)

PROMPT_TEXT = "PROMPT-MARK-3307 what is the weather for bob"
INSTRUCTION_TEXT = "INSTRUCTION-MARK-1188 answer briefly"
RESULT_TEXT = "RESULT-MARK-6620 sunny"
TOOL_ERROR_TEXT = "TOOL-ERROR-MARK-2291 the tool broke"
REPLACED = "<content replaced>"
MARKS = (PROMPT_TEXT, INSTRUCTION_TEXT, RESULT_TEXT, TOOL_ERROR_TEXT, ANSWER_TEXT, TOOL_ARG_VALUE)


def get_weather(query: str) -> dict[str, str]:
    """Return the weather for a place."""
    return {"forecast": RESULT_TEXT, "query": query}


def broken_lookup(query: str) -> dict[str, str]:
    """A tool that always fails."""
    raise RuntimeError(TOOL_ERROR_TEXT + query)


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        for mark in MARKS:
            if mark in value:
                return REPLACED
        # Halves of the streamed answer.
        if len(value) > 4 and value in ANSWER_TEXT:
            return REPLACED
        return value
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


def _dump(obj: Any) -> Any:
    dump = getattr(obj, "model_dump", None)
    if callable(dump):
        return dump(mode="json", exclude_none=True)
    return obj


def _ctx(ctx: Any) -> dict[str, Any]:
    inv = getattr(ctx, "_invocation_context", None)
    run_config = getattr(inv, "run_config", None)
    mode = getattr(run_config, "streaming_mode", None)
    out: dict[str, Any] = {
        "agent_name": ctx.agent_name,
        "invocation_id": ctx.invocation_id,
        "_invocation_context": {
            "app_name": getattr(inv, "app_name", None),
            "user_id": getattr(inv, "user_id", None),
            "branch": getattr(inv, "branch", None),
            "session": {"id": inv.session.id} if inv is not None else None,
            "run_config": {"streaming_mode": getattr(mode, "value", mode)},
        },
    }
    for attr in ("function_call_id", "node_path"):
        value = getattr(ctx, attr, None)
        if isinstance(value, str):
            out[attr] = value
    return out


def _error(error: BaseException) -> dict[str, Any]:
    out: dict[str, Any] = {"class": type(error).__name__, "message": REPLACED}
    for attr in ("code", "status"):
        value = getattr(error, attr, None)
        if isinstance(value, (int, str)):
            out[attr] = value
    return out


def _tool(tool: Any) -> dict[str, Any]:
    return {
        "name": tool.name,
        "class": type(tool).__name__,
        "is_long_running": bool(getattr(tool, "is_long_running", False)),
    }


async def run(out: Path) -> None:
    from google.adk.agents import LlmAgent
    from google.adk.agents.run_config import RunConfig
    from google.adk.plugins.base_plugin import BasePlugin
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types

    records: list[dict[str, Any]] = []
    scenario = {"name": ""}

    def add(callback: str, **kw: Any) -> None:
        records.append({"scenario": scenario["name"], "callback": callback, **kw})

    class Capture(BasePlugin):
        def __init__(self) -> None:
            super().__init__(name="capture")

        async def before_model_callback(self, *, callback_context: Any, llm_request: Any) -> None:
            add("before_model", context=_ctx(callback_context), llm_request=_dump(llm_request))

        async def after_model_callback(self, *, callback_context: Any, llm_response: Any) -> None:
            add("after_model", context=_ctx(callback_context), llm_response=_dump(llm_response))

        async def on_model_error_callback(
            self, *, callback_context: Any, llm_request: Any, error: BaseException
        ) -> None:
            add(
                "on_model_error",
                context=_ctx(callback_context),
                llm_request=_dump(llm_request),
                error=_error(error),
            )

        async def before_tool_callback(
            self, *, tool: Any, tool_args: Any, tool_context: Any
        ) -> None:
            add("before_tool", tool=_tool(tool), tool_args=tool_args, context=_ctx(tool_context))

        async def after_tool_callback(
            self, *, tool: Any, tool_args: Any, tool_context: Any, result: Any
        ) -> None:
            add(
                "after_tool",
                tool=_tool(tool),
                tool_args=tool_args,
                context=_ctx(tool_context),
                result=result,
            )

        async def on_tool_error_callback(
            self, *, tool: Any, tool_args: Any, tool_context: Any, error: BaseException
        ) -> None:
            add(
                "on_tool_error",
                tool=_tool(tool),
                tool_args=tool_args,
                context=_ctx(tool_context),
                error=_error(error),
            )

    scenarios: list[tuple[str, str, list[Any], bool]] = [
        ("model_call", "gemini-2.5-flash", [], False),
        ("streamed_model_call_with_tool", "gemini-2.5-flash", [get_weather], True),
        ("failed_model_call", FAIL_MODEL, [], False),
        ("tool_call", "gemini-2.5-flash", [get_weather], False),
        ("failed_tool_call", "gemini-2.5-flash", [broken_lookup], False),
    ]
    for name, model, tools, stream in scenarios:
        scenario["name"] = name
        agent = LlmAgent(
            name="weather_agent", model=model, instruction=INSTRUCTION_TEXT, tools=tools
        )
        runner = Runner(
            app_name="weather_app",
            agent=agent,
            session_service=InMemorySessionService(),
            plugins=[Capture()],
        )
        session = await runner.session_service.create_session(
            app_name="weather_app", user_id="user-1"
        )
        # StreamingMode is not re-exported the same way by every ADK release.
        mode = type(RunConfig().streaming_mode)
        config = RunConfig(streaming_mode=mode.SSE if stream else mode.NONE)
        message = types.Content(role="user", parts=[types.Part(text=PROMPT_TEXT)])
        try:
            async for _ in runner.run_async(
                user_id="user-1", session_id=session.id, new_message=message, run_config=config
            ):
                pass
        except Exception as exc:
            records.append({"scenario": name, "callback": "run_raised", "error": _error(exc)})
    version = importlib.metadata.version("google-adk")
    document = {"google_adk": version, "records": _scrub(records)}
    out.write_text(json.dumps(document, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {len(records)} records for google-adk {version} to {out}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    with serve() as url:
        os.environ["GOOGLE_GEMINI_BASE_URL"] = url
        os.environ["GOOGLE_API_KEY"] = FAKE_KEY
        os.environ.pop("GOOGLE_GENAI_USE_VERTEXAI", None)
        asyncio.run(run(args.out))


if __name__ == "__main__":
    main()
