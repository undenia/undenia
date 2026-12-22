# SPDX-License-Identifier: Apache-2.0
"""The command Goose runs for each tool hook.

Goose runs ``sh -c <command>`` with the event as JSON on stdin and waits for it
(30 s by default, the plugin sets a lower ``timeout``). This module reads the
payload, declares the events of :mod:`._mapping` and **always exits 0 without
writing to stdout**: a ``PreToolUse`` hook that exits 2 or prints
``{"decision": "block"}`` would deny the tool call, so neither can happen here.
Failures are written, without content, to a small log file and counted; the
count is declared with the next event that gets through
(``connector_dropped``).
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import IO, Any

from undenia.client import Client
from undenia.encoding import uuid7

from ._config import HookConfig, default_log_file, load_config, resolve_token
from ._mapping import DeclaredEvent, build_events

__all__ = ["ClientFactory", "HookOutcome", "main", "run_hook"]

MAX_PAYLOAD_BYTES = 256 * 1024 * 1024
MAX_LOG_BYTES = 1024 * 1024
DROPPED_FILE = "goose-hooks.dropped"

ClientFactory = Callable[[HookConfig, Mapping[str, str]], Client]


class HookOutcome:
    """What one run did, for the tests (the process itself only exits 0)."""

    def __init__(self) -> None:
        self.declared = 0
        self.sent = 0
        self.dropped = 0
        self.error: str | None = None


def default_client(config: HookConfig, env: Mapping[str, str]) -> Client:
    endpoint = env.get("UNDENIA_ENDPOINT", "").strip() or config.endpoint
    agent_id = env.get("UNDENIA_GOOSE_AGENT_ID", "").strip() or config.agent_id
    return Client(
        endpoint,
        agent_id=agent_id,
        agent_name=config.agent_name,
        token=resolve_token(config, env) or "",
        timeout=config.timeout,
        max_retries=1,
        flush_interval=0.01,
        backoff_base=0.05,
        backoff_max=0.2,
    )


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[IO[str]]:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, "r+", encoding="utf-8") as handle:
        try:
            import fcntl  # noqa: PLC0415 - POSIX only

            fcntl.flock(handle, fcntl.LOCK_EX)
        except ImportError:  # pragma: no cover - Windows: best effort
            pass
        yield handle


def _take_dropped(path: Path) -> int:
    """Read and reset the count of events earlier runs could not send."""
    with contextlib.suppress(OSError, ValueError), _locked(path) as handle:
        text = handle.read().strip()
        count = int(text) if text else 0
        if count:
            handle.seek(0)
            handle.truncate()
        return max(0, count)
    return 0


def _add_dropped(path: Path, count: int) -> None:
    if count <= 0:
        return
    with contextlib.suppress(OSError, ValueError), _locked(path) as handle:
        text = handle.read().strip()
        total = (int(text) if text else 0) + count
        handle.seek(0)
        handle.truncate()
        handle.write(str(total))


def _log(path: Path, record: Mapping[str, Any]) -> None:
    """Append one JSON line; rotate to ``.1`` past 1 MiB. Never raises."""
    with contextlib.suppress(OSError, ValueError, TypeError):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
            path.replace(path.with_name(path.name + ".1"))
        line = json.dumps(
            {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **record},
            ensure_ascii=True,
        )
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def _read_payload(stream: IO[bytes]) -> bytes | None:
    data = stream.read(MAX_PAYLOAD_BYTES + 1)
    if len(data) > MAX_PAYLOAD_BYTES:
        # Drain the rest so Goose's writer is not left blocked, then give up.
        while stream.read(1024 * 1024):
            pass
        return None
    return data


def _parse(raw: bytes | None) -> dict[str, Any]:
    if raw is None:
        raise ValueError("payload larger than 256 MiB")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise TypeError("payload is not a JSON object")
    return parsed


def _short(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Labels safe to log: the event and the tool name, never arguments or results."""
    out: dict[str, Any] = {}
    for key in ("event", "tool_name", "tool_call_id"):
        value = payload.get(key)
        if isinstance(value, str):
            out[key] = value[:256]
    return out


def run_hook(
    stdin: IO[bytes],
    env: Mapping[str, str],
    *,
    plugin_root: Path | None = None,
    client_factory: ClientFactory = default_client,
) -> HookOutcome:
    """Handle one hook invocation. Never raises."""
    outcome = HookOutcome()
    log_file = default_log_file(env)
    payload: Mapping[str, Any] = {}
    try:
        root = plugin_root or Path(env.get("PLUGIN_ROOT") or Path(__file__).parent)
        config = load_config(root)
        if config.log_file:
            log_file = Path(config.log_file).expanduser()
        payload = _parse(_read_payload(stdin))
        events: list[DeclaredEvent] = build_events(
            payload,
            mode=config.mode,
            goose_version=config.goose_version,
            skip_extensions=config.skip_extensions,
            unique=uuid7(),
        )
        if not events:
            return outcome
        _send(events, config, env, log_file, outcome, client_factory)
    except BaseException as exc:  # a hook must never break Goose
        outcome.error = type(exc).__name__
        outcome.dropped = max(outcome.dropped, outcome.declared - outcome.sent)
        _log(log_file, {**_short(payload), "error": outcome.error})
    return outcome


def _send(
    events: list[DeclaredEvent],
    config: HookConfig,
    env: Mapping[str, str],
    log_file: Path,
    outcome: HookOutcome,
    client_factory: ClientFactory,
) -> None:
    dropped_file = log_file.with_name(DROPPED_FILE)
    earlier = _take_dropped(dropped_file)
    outcome.declared = len(events)
    try:
        client = client_factory(config, env)
        try:
            for event in events:
                data = dict(event.data)
                if earlier:
                    data["connector_dropped"] = earlier
                client.emit(event.kind, data)
        finally:
            client.close(timeout=config.timeout + 0.5)
        stats = client.stats
        outcome.sent = min(stats.sent, len(events))
        if stats.last_error and outcome.sent < len(events):
            outcome.error = stats.last_error
    except BaseException:
        # `earlier` travelled with the events that were sent, if any.
        _add_dropped(dropped_file, (0 if outcome.sent else earlier) + len(events) - outcome.sent)
        raise
    outcome.dropped = len(events) - outcome.sent
    if outcome.dropped:
        _add_dropped(dropped_file, (0 if outcome.sent else earlier) + outcome.dropped)
        _log(
            log_file,
            {
                "event": events[0].data.get("goose_event"),
                "tool_name": events[0].data.get("tool"),
                "error": outcome.error or "not sent",
                "dropped": outcome.dropped,
            },
        )


def main(argv: list[str] | None = None) -> int:
    """Entry point of ``python -m undenia_goose_hooks hook``. Always returns 0."""
    del argv
    with contextlib.suppress(BaseException):
        run_hook(sys.stdin.buffer, os.environ)
    with contextlib.suppress(BaseException):
        sys.stdout.flush()
    return 0
