# SPDX-License-Identifier: Apache-2.0
"""Capture the hook arguments of a real Hermes Agent as test fixtures.

    uv run python tests/fixtures/capture.py --out tests/fixtures/hermes-<version>.json

Runs Hermes headless against the fake provider with a small plugin that writes the
keyword arguments of every hook to a file, for five scenarios (model call, streamed
model call with a tool call, failed model call, tool call, failed tool call). Every
prompt, answer, file content, path and message is then replaced, and the long raw
fields are cut down, so the fixtures hold no real content.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.metadata
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_provider import serve  # type: ignore[import-not-found]
from hermes_runner import HermesHome  # type: ignore[import-not-found]

HOOKS = [
    "pre_api_request",
    "post_api_request",
    "api_request_error",
    "pre_auxiliary_call",
    "post_auxiliary_call",
    "pre_tool_call",
    "on_tool_start",
    "post_tool_call",
]
CAPTURE_PLUGIN_TEMPLATE = """
import json, os
OUT = os.environ["CAPTURE_OUT"]
def _mk(name):
    def cb(**kw):
        with open(OUT, "a", encoding="utf-8") as f:
            f.write(json.dumps({"hook": name, "kwargs": kw}, default=lambda o: {
                "__object__": type(o).__name__,
                "content": getattr(o, "content", None),
                "tool_calls": len(getattr(o, "tool_calls", None) or []),
            }) + "\\n")
    return cb
def register(ctx):
    from hermes_cli.plugins import VALID_HOOKS
    for h in HOOK_NAMES:
        if h in VALID_HOOKS:
            ctx.register_hook(h, _mk(h))
"""
CAPTURE_PLUGIN = CAPTURE_PLUGIN_TEMPLATE.replace("HOOK_NAMES", repr(HOOKS))

REPLACED = "<content replaced>"
SCENARIOS = {
    "model_call": "Say hello",
    "tool_call": "please [tool] {ok}",
    "tool_call_failed": "please [tool] {missing}",
    "model_call_failed": "please [fail] now",
}
RAW_KEYS = {"user_message", "system_prompt", "conversation_history", "request_messages"}


def _scrub(hook: str, kwargs: dict[str, Any]) -> dict[str, Any]:
    out = dict(kwargs)
    for key in RAW_KEYS & out.keys():
        out[key] = [] if isinstance(out[key], list) else REPLACED
    for key in ("request", "response"):
        envelope = out.get(key)
        if isinstance(envelope, dict):
            body = envelope.get("body")
            if isinstance(body, dict):
                if "messages" in body:
                    body["messages"] = [{"role": "user", "content": REPLACED}]
                if "tools" in body:
                    body["tools"] = [
                        {"type": "function", "function": {"name": t["function"]["name"]}}
                        for t in body["tools"]
                        if isinstance(t, dict) and isinstance(t.get("function"), dict)
                    ]
            message = envelope.get("assistant_message")
            if isinstance(message, dict) and message.get("content"):
                message["content"] = REPLACED
    message = out.get("assistant_message")
    if isinstance(message, dict) and message.get("content"):
        message["content"] = REPLACED
    if isinstance(out.get("args"), dict) and "path" in out["args"]:
        out["args"] = {**out["args"], "path": "/workspace/example.txt"}
    if hook == "post_tool_call" and isinstance(out.get("result"), str):
        result = json.loads(out["result"])
        if "content" in result:
            result["content"] = REPLACED
        if "error" in result:
            result["error"] = REPLACED
        out["result"] = json.dumps(result)
    if out.get("error_message"):
        out["error_message"] = REPLACED
    if isinstance(out.get("error"), dict) and "message" in out["error"]:
        out["error"] = {**out["error"], "message": REPLACED}
    elif isinstance(out.get("error"), str):
        out["error"] = REPLACED
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--hermes", default=None, help="hermes executable (default: this env)")
    parser.add_argument(
        "--hermes-version", default=None, help="recorded version (default: this env)"
    )
    args = parser.parse_args()
    server = serve()
    work = Path(tempfile.mkdtemp(prefix="hermes-capture-"))
    plugin = work / "home" / "plugins" / "capture"
    plugin.mkdir(parents=True)
    (plugin / "plugin.yaml").write_text("name: capture\nversion: '0.1'\n", encoding="utf-8")
    (plugin / "__init__.py").write_text(CAPTURE_PLUGIN, encoding="utf-8")
    ok = work / "input.txt"
    ok.write_text("fixture file content\n", encoding="utf-8")
    home = HermesHome(
        work / "home",
        base_url=f"http://127.0.0.1:{server.server_port}/v1",
        plugins=["capture"],
        hermes=args.hermes,
    )
    fixtures: dict[str, Any] = {}
    try:
        for name, prompt in SCENARIOS.items():
            out = work / f"{name}.jsonl"
            home.stop()  # a fresh gateway (Hermes 1.x) reads this scenario's CAPTURE_OUT
            done = home.chat(
                prompt.format(ok=ok, missing=work / "missing.txt"),
                env={"CAPTURE_OUT": str(out)},
            )
            if done.returncode not in (0, 1):
                print(done.stdout, done.stderr, file=sys.stderr)
                return 1
            lines = out.read_text(encoding="utf-8").splitlines() if out.exists() else []
            calls = [json.loads(line) for line in lines]
            fixtures[name] = [
                {"hook": c["hook"], "kwargs": _scrub(c["hook"], c["kwargs"])} for c in calls
            ]
    finally:
        home.stop()
        server.shutdown()
    version = args.hermes_version
    if version is None:
        with contextlib.suppress(importlib.metadata.PackageNotFoundError):
            version = importlib.metadata.version("hermes-agent")
    text = json.dumps({"hermes_version": version, "scenarios": fixtures}, indent=1) + "\n"
    # Paths of the throwaway directory (in tool arguments, results and hints).
    text = text.replace(str(work), "/workspace")
    # Hermes 1.x session ids end in 64 hex digits: shorten them (secret scanners flag those).
    text = re.sub(r"\b([0-9a-f]{16})[0-9a-f]{48}\b", r"\1", text)
    args.out.write_text(text, encoding="utf-8")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
