# SPDX-License-Identifier: Apache-2.0
"""Record the CrewAI events of a small crew, to refresh the JSON fixtures next to this file.

Runs one crew (one agent, one task, one tool) against the fake provider of
``tests/fake_provider.py``, so no model provider and no key are involved, and
writes ``crewai-<version>-<scenario>.json``: the events the connector listens
to, with the attributes of their source that it reads. The texts in them are
the test marks of the fake provider, not real content.

Usage, in an environment where the CrewAI version to record is installed::

    python tests/fixtures/capture.py ok|stream|llm-failure|tool-failure|litellm
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("CREWAI_TESTING", "true")
os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import crewai  # noqa: E402
from crewai import LLM, Agent, Crew, Task  # noqa: E402
from crewai.events import (  # noqa: E402
    BaseEventListener,
    CrewKickoffStartedEvent,
    LLMCallCompletedEvent,
    LLMCallFailedEvent,
    LLMCallStartedEvent,
    ToolUsageErrorEvent,
    ToolUsageFinishedEvent,
    ToolUsageStartedEvent,
    crewai_event_bus,
)
from crewai.tools import tool  # noqa: E402

from fake_provider import FAIL_MODEL, fake_provider  # type: ignore[import-not-found]  # noqa: E402

EVENTS = (
    CrewKickoffStartedEvent,
    LLMCallStartedEvent,
    LLMCallCompletedEvent,
    LLMCallFailedEvent,
    ToolUsageStartedEvent,
    ToolUsageFinishedEvent,
    ToolUsageErrorEvent,
)
# Objects and callables: not JSON, and never read by the connector; agent_key
# is a hex digest that secret scanners mistake for a key.
DROP = {
    "agent",
    "agent_key",
    "from_task",
    "from_agent",
    "callbacks",
    "available_functions",
    "inputs",
}

records: list[dict[str, Any]] = []
lock = threading.Lock()


def _source(source: Any, cls: type) -> dict[str, Any]:
    out: dict[str, Any] = {"type": type(source).__name__}
    if cls is CrewKickoffStartedEvent:
        out["name"] = source.name
        out["agents"] = [{"id": str(a.id), "role": a.role} for a in source.agents]
        out["tasks"] = [{"id": str(t.id), "name": t.name} for t in source.tasks]
    elif cls.__name__.startswith("LLM"):
        for attr in ("provider", "is_litellm", "base_url"):
            out[attr] = getattr(source, attr, None)
    return out


class Recorder(BaseEventListener):  # type: ignore[misc]
    def setup_listeners(self, crewai_event_bus: Any) -> None:
        for cls in EVENTS:
            crewai_event_bus.on(cls)(self._make(cls))

    @staticmethod
    def _make(event_class: type) -> Any:
        def handler(source: Any, event: Any) -> None:
            data = event.to_json(exclude=DROP)
            name = event_class.__name__
            with lock:
                records.append(
                    {"class": name, "source": _source(source, event_class), "event": data}
                )

        return handler


@tool("word_count")  # type: ignore[untyped-decorator]
def word_count(text: str) -> str:
    """Count the words in a text."""
    return f"TOOL-RESULT-MARK {len(text.split())} words"


@tool("broken_tool")  # type: ignore[untyped-decorator]
def broken_tool(text: str) -> str:
    """A tool that always fails."""
    raise RuntimeError("TOOL-ERROR-MARK " + text)


def main(scenario: str) -> None:
    Recorder()
    with fake_provider() as provider:
        llm = LLM(
            model=f"openai/{FAIL_MODEL}" if scenario == "llm-failure" else "openai/gpt-fake",
            base_url=provider.base_url,
            api_key="test-key-not-real",
            stream=scenario == "stream",
            max_retries=0,
            is_litellm=scenario == "litellm",
        )
        agent = Agent(
            role="Researcher",
            goal="count words",
            backstory="PROMPT-MARK backstory",
            llm=llm,
            tools=[broken_tool if scenario == "tool-failure" else word_count],
            max_iter=3,
        )
        task = Task(
            name="count-task",
            description="PROMPT-MARK-7731 count the words",
            expected_output="a number",
            agent=agent,
        )
        try:
            Crew(name="audit-crew", agents=[agent], tasks=[task]).kickoff()
        except Exception as exc:
            print("crew failed:", type(exc).__name__)
        crewai_event_bus.flush()
        time.sleep(0.5)
    with lock:
        ordered = sorted(records, key=lambda r: r["event"].get("emission_sequence") or 0)
    out = HERE / f"crewai-{crewai.__version__}-{scenario}.json"
    out.write_text(json.dumps(ordered, indent=1, sort_keys=True, default=str) + "\n")
    print("wrote", out.name, len(ordered), "events")


if __name__ == "__main__":
    main(sys.argv[1])
