# SPDX-License-Identifier: Apache-2.0
"""Starts one conversation through the OpenHands GUI's REST API and waits for its end.

Used by the CI run of the example: the GUI starts a sandbox (agent server),
the agent calls the fake model through the gateway, calls the MCP tool through
the gateway, then finishes. The fake provider writes "finish" to its progress
file when it has asked the agent to finish.

    python drive.py <progress file> [--url http://127.0.0.1:3000] [--timeout 900]
"""

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

PROMPT = "GUI-PROMPT-MARK-9301 call the echo tool, then finish"


def call(url: str, method: str = "GET", body: object = None) -> object:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("content-type", "application/json")
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read() or b"null")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("progress", type=Path)
    parser.add_argument("--url", default="http://127.0.0.1:3000")
    parser.add_argument("--timeout", type=float, default=900)
    args = parser.parse_args()
    deadline = time.monotonic() + args.timeout
    while True:
        try:
            call(f"{args.url}/api/v1/settings")
            break
        except Exception as exc:
            if time.monotonic() > deadline:
                print(f"OpenHands did not answer: {exc}", file=sys.stderr)
                return 1
            time.sleep(3)
    start = {
        "initial_message": {
            "role": "user",
            "content": [{"type": "text", "text": PROMPT}],
            "run": True,
        },
        "title": "Undenia example",
    }
    task = call(f"{args.url}/api/v1/app-conversations", "POST", start)
    print("start task:", json.dumps(task)[:400])
    task_id = task["id"]
    status = None
    while time.monotonic() < deadline:
        tasks = call(f"{args.url}/api/v1/app-conversations/start-tasks?ids={task_id}")
        current = tasks[0] if isinstance(tasks, list) and tasks else {}
        if current.get("status") != status:
            status = current.get("status")
            print("start task status:", status, current.get("detail") or "")
        if status == "ERROR":
            return 1
        if status == "READY":
            break
        time.sleep(3)
    print(
        "conversation:", current.get("app_conversation_id"), "sandbox:", current.get("sandbox_id")
    )
    while time.monotonic() < deadline:
        done = args.progress.exists() and "finish" in args.progress.read_text().split()
        if done:
            print(args.progress.read_text())
            time.sleep(10)  # the agent runs `finish`, the gateway checkpoints
            return 0
        time.sleep(3)
    print("timed out; fake provider progress:", file=sys.stderr)
    if args.progress.exists():
        print(args.progress.read_text(), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
