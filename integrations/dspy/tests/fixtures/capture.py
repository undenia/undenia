# SPDX-License-Identifier: Apache-2.0
"""Record what the installed DSPy hands to a callback, for the replay tests.

    uv run python -m tests.fixtures.capture

writes ``tests/fixtures/dspy-<version>.json``. The content is that of the test
scenarios; nothing real is in it.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from importlib.metadata import version
from pathlib import Path
from typing import Any

os.environ.setdefault("DSPY_CACHEDIR", tempfile.mkdtemp(prefix="dspy-undenia-capture-"))

import dspy
from dspy.utils.callback import ACTIVE_CALL_ID, BaseCallback

from dspy_undenia._mapping import request_body, to_jsonable
from tests import scenarios
from tests.fake_openai import serve


class Recorder(BaseCallback):  # type: ignore[misc]
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def _start(self, kind: str, call_id: str, instance: Any, inputs: Any) -> None:
        self.records.append(
            {
                "event": "start",
                "kind": kind,
                "id": call_id,
                "parent": ACTIVE_CALL_ID.get(),
                "class": type(instance).__name__,
                "attributes": {
                    k: getattr(instance, k)
                    for k in ("model", "model_type", "name")
                    if isinstance(getattr(instance, k, None), str)
                },
                "inputs": {} if kind == "module" else to_jsonable(request_body(inputs)),
            }
        )
        self.instances = {**getattr(self, "instances", {}), call_id: instance}

    def _end(self, kind: str, call_id: str, outputs: Any, error: BaseException | None) -> None:
        record: dict[str, Any] = {
            "event": "end",
            "kind": kind,
            "id": call_id,
            "outputs": None if kind == "module" else to_jsonable(outputs),
            "error": type(error).__name__ if error else None,
        }
        if kind == "lm" and error is None:
            entry = self.instances[call_id].history[-1]
            response = entry.get("response")
            record["same_object"] = "outputs" if entry.get("outputs") is outputs else "response"
            record["history"] = {k: to_jsonable(entry.get(k)) for k in ("response_model", "usage")}
            record["cache_hit"] = getattr(response, "cache_hit", None)
        self.records.append(record)

    def on_lm_start(self, call_id: str, instance: Any, inputs: Any) -> None:
        self._start("lm", call_id, instance, inputs)

    def on_lm_end(self, call_id: str, outputs: Any, exception: Any = None) -> None:
        self._end("lm", call_id, outputs, exception)

    def on_tool_start(self, call_id: str, instance: Any, inputs: Any) -> None:
        self._start("tool", call_id, instance, inputs)

    def on_tool_end(self, call_id: str, outputs: Any, exception: Any = None) -> None:
        self._end("tool", call_id, outputs, exception)

    def on_module_start(self, call_id: str, instance: Any, inputs: Any) -> None:
        self._start("module", call_id, instance, inputs)

    def on_module_end(self, call_id: str, outputs: Any, exception: Any = None) -> None:
        self._end("module", call_id, outputs, exception)


def capture(run: Any) -> list[dict[str, Any]]:
    recorder = Recorder()
    with dspy.context(callbacks=[recorder]), contextlib.suppress(Exception):
        run()
    return recorder.records


def main() -> None:
    with serve() as url:
        dspy.configure(lm=scenarios.lm(url, cache=True))
        recorded = {
            "model_call": capture(lambda: scenarios.ask(scenarios.PayrollReview())),
            "cached_model_call": capture(lambda: scenarios.ask(scenarios.PayrollReview())),
            "failed_model_call": capture(lambda: scenarios.lm(url, model="openai/fails")("hi")),
            "agent": capture(lambda: scenarios.ask(scenarios.agent())),
            "failed_tool_call": capture(lambda: dspy.Tool(scenarios.broken)(query="robert")),
        }
    release = version("dspy")
    path = Path(__file__).parent / f"dspy-{release}.json"
    text = json.dumps({"dspy": release, "scenarios": recorded}, indent=1, sort_keys=True)
    path.write_text(text + "\n")
    print(path)


if __name__ == "__main__":
    main()
