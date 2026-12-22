# SPDX-License-Identifier: Apache-2.0
"""The CrewAI application of the end-to-end check, run by ``run.py`` in its own process.

It is what a user writes: one import enables the connector (configured from
``UNDENIA_*`` environment variables), then ordinary crews run. Their model
calls go through ``undenia-gateway`` (``E2E_GATEWAY_BASE_URL``, gateway token
as API key); the connector declares each call and each tool use to the same
gateway.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("CREWAI_TESTING", "true")
os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")

from crewai import LLM, Agent, Crew, Task
from crewai.mcp import MCPServerStdio
from crewai.tools import tool

import crewai_undenia.listener  # enables the connector: the one line a user adds

PROMPT = os.environ["E2E_PROMPT"]
RESULT_MARK = os.environ["E2E_RESULT_MARK"]
MCP_SERVER = Path(__file__).resolve().parent.parent / "tests" / "mcp_server.py"


@tool("word_count")  # type: ignore[untyped-decorator]
def word_count(text: str) -> str:
    """Count the words in a text."""
    return f"{RESULT_MARK} {len(text.split())} words"


def llm(model: str) -> LLM:
    return LLM(
        model=f"openai/{model}",
        base_url=os.environ["E2E_GATEWAY_BASE_URL"],
        api_key=os.environ["E2E_GATEWAY_TOKEN"],
        max_retries=0,
    )


def crew(name: str, model: str, **agent_options: object) -> Crew:
    agent = Agent(
        role="Researcher",
        goal="count words",
        backstory="works for alice",
        llm=llm(model),
        max_iter=3,
        **agent_options,
    )
    task = Task(name="count-task", description=PROMPT, expected_output="a number", agent=agent)
    return Crew(name=name, agents=[agent], tasks=[task])


def strict_down() -> int:
    """Strict mode, Undenia unreachable: the crew must fail before any model call."""
    try:
        result = crew("strict-down-crew", "gpt-fake", tools=[word_count]).kickoff()
    except Exception as exc:
        print("strict crew refused:", type(exc).__name__)
    else:
        print("strict crew ran without Undenia:", result)
        return 1
    stats = crewai_undenia.listener.listener.stats
    print("connector stats:", stats)
    return 0 if stats.strict_refused > 0 and stats.strict_declared == 0 else 1


def strict_up() -> int:
    """Strict mode, Undenia reachable: the crew runs and each call is declared first."""
    print("strict crew:", crew("strict-crew", "gpt-fake", tools=[word_count]).kickoff())
    listener = crewai_undenia.listener.listener
    ok = listener.close(timeout=10.0)
    print("connector stats:", listener.stats)
    return 0 if ok and listener.stats.strict_declared == 3 else 1


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "default"
    if mode == "strict-down":
        return strict_down()
    if mode == "strict-up":
        return strict_up()
    print("local tool:", crew("audit-crew", "gpt-fake", tools=[word_count]).kickoff())
    mcp = MCPServerStdio(command=sys.executable, args=[str(MCP_SERVER)])
    print("mcp tool:", crew("mcp-crew", "gpt-fake", mcps=[mcp]).kickoff())
    try:
        crew("failing-crew", "gpt-fail", tools=[word_count]).kickoff()
    except Exception as exc:
        print("failing crew raised", type(exc).__name__)
    else:
        print("failing crew did not fail")
        return 1
    listener = crewai_undenia.listener.listener
    ok = listener.close(timeout=10.0)
    print("connector stats:", listener.stats)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
