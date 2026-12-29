# SPDX-License-Identifier: Apache-2.0
"""Record the spans the installed Haystack opens, for the replay tests.

    uv run python -m tests.fixtures.capture

writes ``tests/fixtures/haystack-<version>.json``. The content is that of the
test scenarios; nothing real is in it.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from importlib.metadata import version
from pathlib import Path
from typing import Any

from haystack import tracing
from haystack.dataclasses import ChatMessage
from haystack.tracing import Span, Tracer

from tests import scenarios
from tests.fake_openai import serve

KEPT_TAGS = (
    "haystack.component.name",
    "haystack.component.type",
    "haystack.component.input_spec",
    "haystack.component.output_spec",
    "haystack.pipeline.metadata",
    "haystack.tool.name",
    "haystack.tool.error",
)


def plain(value: Any) -> Any:
    """JSON form that ``tests/test_replay.py`` can turn back into Haystack objects."""
    if isinstance(value, ChatMessage):
        return {"$chat_message": value.to_dict()}
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return {"$object": type(value).__name__}


class RecordingSpan(Span):
    def __init__(self, record: dict[str, Any]) -> None:
        self.record = record

    def set_tag(self, key: str, value: Any) -> None:
        if key in KEPT_TAGS:
            self.record["tags"][key] = plain(value)

    def set_content_tag(self, key: str, value: Any) -> None:
        if key.endswith((".input", ".output")):
            self.record["content"][key] = plain(value)


class RecordingTracer(Tracer):
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []
        self.open: list[RecordingSpan] = []

    @contextlib.contextmanager
    def trace(
        self,
        operation_name: str,
        tags: dict[str, Any] | None = None,
        parent_span: Span | None = None,
    ) -> Iterator[Span]:
        parent = parent_span if isinstance(parent_span, RecordingSpan) else None
        record: dict[str, Any] = {
            "id": len(self.records),
            "parent": parent.record["id"] if parent else None,
            "operation": operation_name,
            "tags": {},
            "content": {},
            "error": None,
        }
        self.records.append(record)
        span = RecordingSpan(record)
        span.set_tags(tags or {})
        for key in ("input_spec", "output_spec"):
            spec = record["tags"].get(f"haystack.component.{key}")
            if spec is not None:  # the names are what matters
                record["tags"][f"haystack.component.{key}"] = dict.fromkeys(spec)
        self.open.append(span)
        try:
            yield span
        except Exception as exc:
            record["error"] = type(exc.__cause__ or exc).__name__
            raise
        finally:
            self.open.remove(span)

    def current_span(self) -> Span | None:
        return self.open[-1] if self.open else None


def capture(run: Any) -> list[dict[str, Any]]:
    tracer = RecordingTracer()
    tracing.enable_tracing(tracer)
    with contextlib.suppress(Exception):
        run()
    tracing.disable_tracing()
    return tracer.records


def main() -> None:
    with serve() as url:
        tools = (scenarios.lookup_tool(), scenarios.broken_tool())
        recorded = {
            "model_call": capture(lambda: scenarios.ask(scenarios.rag_pipeline(url))),
            "streamed_model_call": capture(
                lambda: scenarios.ask(scenarios.rag_pipeline(url, streaming=True))
            ),
            "failed_model_call": capture(
                lambda: scenarios.ask(scenarios.rag_pipeline(url, model="fails"))
            ),
            "tool_calls": capture(
                lambda: scenarios.ask_agent(scenarios.agent_pipeline(url, *tools))
            ),
        }
    release = version("haystack-ai")
    path = Path(__file__).parent / f"haystack-{release}.json"
    text = json.dumps({"haystack": release, "scenarios": recorded}, indent=1, sort_keys=True)
    path.write_text(text + "\n")
    print(path)


if __name__ == "__main__":
    main()
