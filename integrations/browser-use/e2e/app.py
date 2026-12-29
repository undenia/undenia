# SPDX-License-Identifier: Apache-2.0
"""Three runs of browser-use in a real browser, with the documented setup.

1. a page is opened and read, the agent finishes, the judge reads the run;
2. the agent calls a tool of the application, ``charge_card``, which fails;
3. the provider refuses the model call.

Every text is a mark that must never reach the chain in clear. Prints one JSON
line per run. Environment: that of ``examples/check_invoice.py``, and ``TASK``
to replace the runs by a single one.
"""

from __future__ import annotations

import inspect
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples"))

import check_invoice
import fake_provider

TASK = "CANARY-TASK-8904 is the invoice of alice paid?"
CHARGE = "CANARY-TASK-8905 CHARGE alice"
TOOL_ERROR = "CANARY-TOOLERROR-8906 card declined"
MARKS = (TASK, CHARGE, TOOL_ERROR, fake_provider.PAGE, fake_provider.FINAL, fake_provider.NOTE)


def run(task: str, model: str = "gpt-e2e", judge: bool = False) -> dict[str, Any]:
    """One task; how long it took and how it ended."""
    from browser_use import Agent, Browser, ChatOpenAI, Tools

    tools = Tools()

    @tools.action("Charge the customer's card")  # type: ignore[untyped-decorator, unused-ignore]
    def charge_card(note: str) -> str:
        raise RuntimeError(TOOL_ERROR)

    browser = Browser("chromium", headless=True, executable_path=os.environ.get("CHROME_PATH"))
    # The first 1.0 releases have no judge.
    options: dict[str, Any] = (
        {"judge": judge} if "judge" in inspect.signature(Agent).parameters else {}
    )
    agent = Agent(task, llm=ChatOpenAI(model), browser=browser, tools=tools, **options)
    started = time.monotonic()
    result = agent.run_sync(max_steps=5, timeout=60)
    return {
        "seconds": round(time.monotonic() - started, 1),
        "final": result.final_result(),
        "error": result.error is not None,
        "judged": getattr(result, "judgement", None) is not None,
    }


def main() -> int:
    provider = check_invoice.setup_tracing()
    single = os.environ.get("TASK")
    if single:
        print(json.dumps(run(single)), flush=True)
    else:
        print(json.dumps(run(TASK, judge=True)), flush=True)
        print(json.dumps(run(CHARGE)), flush=True)
        print(json.dumps(run(TASK, model=fake_provider.FAIL_MODEL)), flush=True)
    provider.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
