# SPDX-License-Identifier: Apache-2.0
"""Latency added by the connector (#46).

Default mode: ``litellm.acompletion`` with a mocked answer, without and with
the connector, the connector sending to a local Unix socket (like the sensor).
Strict mode: the time the proxy's pre-call hook takes to declare a request
and get it accepted on the same socket.

    uv run --no-sync python bench/latency.py [--calls 300]
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import socket
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import litellm

from undenia_litellm import UndeniaLogger

MESSAGES = [{"role": "user", "content": "hello " * 50}]


class User:
    key_alias = "bench"
    team_alias = team_id = user_id = end_user_id = token = None


def listen(path: Path) -> None:
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(64)

    def serve() -> None:
        while True:
            conn, _ = server.accept()
            with conn:
                while conn.recv(65536):
                    pass

    threading.Thread(target=serve, daemon=True).start()


def reset_callbacks(logger: UndeniaLogger | None) -> None:
    for name in (
        "callbacks",
        "success_callback",
        "failure_callback",
        "_async_success_callback",
        "_async_failure_callback",
    ):
        setattr(litellm, name, [])
    if logger is not None:
        litellm.callbacks = [logger]


def pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))] * 1000


async def completions(calls: int) -> list[float]:
    out = []
    for _ in range(calls):
        start = time.perf_counter()
        await litellm.acompletion(model="gpt-4o-mini", messages=MESSAGES, mock_response="ok")
        out.append(time.perf_counter() - start)
    return out


async def strict_hook(logger: UndeniaLogger, calls: int) -> list[float]:
    out = []
    for _ in range(calls):
        data: dict[str, Any] = {"model": "gpt-4o-mini", "messages": MESSAGES}
        start = time.perf_counter()
        await logger.async_pre_call_hook(User(), None, data, "acompletion")
        out.append(time.perf_counter() - start)
    return out


def report(name: str, values: list[float]) -> None:
    print(
        f"{name:<42} p50 {pct(values, 0.5):7.2f} ms   p99 {pct(values, 0.99):7.2f} ms   "
        f"mean {statistics.mean(values) * 1000:7.2f} ms"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--calls", type=int, default=300)
    args = parser.parse_args()
    sock = Path(tempfile.mkdtemp()) / "sdk.sock"
    listen(sock)
    endpoint = f"unix://{sock}"
    asyncio.run(completions(20))  # warm-up (imports, caches)

    reset_callbacks(None)
    baseline = asyncio.run(completions(args.calls))
    logger = UndeniaLogger(endpoint, default_agent_id="bench")
    reset_callbacks(logger)
    with_logger = asyncio.run(completions(args.calls))
    logger.close()
    reset_callbacks(None)
    strict = UndeniaLogger(endpoint, default_agent_id="bench", strict=True)
    hook = asyncio.run(strict_hook(strict, args.calls))
    strict.close()

    version = importlib.metadata.version("litellm")
    print(f"{args.calls} calls, Python {sys.version.split()[0]}, LiteLLM {version}")
    report("acompletion, no connector", baseline)
    report("acompletion, connector (default mode)", with_logger)
    report("strict mode: pre-call declaration", hook)
    added = statistics.median(with_logger) - statistics.median(baseline)
    print(f"median added by the default mode: {added * 1000:.2f} ms")


if __name__ == "__main__":
    main()
