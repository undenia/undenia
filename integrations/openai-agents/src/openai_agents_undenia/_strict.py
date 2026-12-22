# SPDX-License-Identifier: Apache-2.0
"""Strict mode: run hooks that declare each call before it runs, and refuse it otherwise.

The tracing processor only sees a span once it has ended, too late to stop
anything. In strict mode, :class:`StrictRunHooks` (passed to ``Runner.run``)
declares the request half of each model call (``on_llm_start``) and each tool
call (``on_tool_start``) with :meth:`undenia.client.Client.send_now`, and
raises :class:`UndeniaStrictModeError` when Undenia does not accept it in
time: the Agents SDK then never sends the model request or runs the tool.
The processor declares the response half when the span ends. See the
"Strict mode" section of ``design/0006-openai-agents-connector.md``.
"""

from __future__ import annotations

import threading
from collections import OrderedDict, deque
from collections.abc import Hashable
from typing import TYPE_CHECKING, Any

from agents import RunHooks

if TYPE_CHECKING:
    from ._processor import UndeniaTracingProcessor

__all__ = ["REFUSAL_MESSAGE", "Pending", "StrictRunHooks", "UndeniaStrictModeError"]

REFUSAL_MESSAGE = "Undenia could not record this call (strict mode): the call was not sent."

_OWN_HOOKS = frozenset({"on_llm_start", "on_tool_start"})


class UndeniaStrictModeError(RuntimeError):
    """Raised by the strict-mode hooks when Undenia could not record a call; it did not run."""

    def __init__(self, message: str = REFUSAL_MESSAGE) -> None:
        super().__init__(message)


class StrictRunHooks(RunHooks[Any]):
    """Run hooks that gate model and tool calls on Undenia; build with ``processor.run_hooks()``.

    ::

        processor = openai_agents_undenia.install(strict=True)
        result = await Runner.run(agent, "...", hooks=processor.run_hooks())

    ``wrapped`` is an application's own ``RunHooks``: every hook is passed on
    to it, after the strict-mode check for ``on_llm_start`` and
    ``on_tool_start``. When the processor is not in strict mode, the hooks
    only pass calls on.
    """

    def __init__(
        self, processor: UndeniaTracingProcessor, wrapped: RunHooks[Any] | None = None
    ) -> None:
        self._processor = processor
        self._wrapped = wrapped
        if wrapped is not None:
            # Hooks this class does not override, including ones that newer SDK
            # versions add, go straight to the application's hooks.
            for name in dir(wrapped):
                if name.startswith("on_") and name not in _OWN_HOOKS:
                    attr = getattr(wrapped, name)
                    if callable(attr):
                        setattr(self, name, attr)

    async def on_llm_start(
        self, context: Any, agent: Any, system_prompt: Any, input_items: Any
    ) -> None:
        await self._processor._strict_llm(agent, system_prompt, input_items)
        if self._wrapped is not None:
            await self._wrapped.on_llm_start(context, agent, system_prompt, input_items)

    async def on_tool_start(self, context: Any, agent: Any, tool: Any) -> None:
        await self._processor._strict_tool(context, agent, tool)
        if self._wrapped is not None:
            await self._wrapped.on_tool_start(context, agent, tool)


class Pending:
    """Tokens of calls declared before they ran, by key, oldest first; bounded."""

    def __init__(self, size: int = 4096) -> None:
        self._size = size
        self._lock = threading.Lock()
        self._queues: OrderedDict[Hashable, deque[str]] = OrderedDict()
        self._count = 0

    def __len__(self) -> int:
        with self._lock:
            return self._count

    def push(self, key: Hashable, token: str) -> None:
        with self._lock:
            queue = self._queues.get(key)
            if queue is None:
                queue = self._queues[key] = deque()
            queue.append(token)
            self._queues.move_to_end(key)
            self._count += 1
            while self._count > self._size:
                _, oldest = self._queues.popitem(last=False)
                self._count -= len(oldest)

    def pop(self, key: Hashable) -> str | None:
        with self._lock:
            queue = self._queues.get(key)
            if not queue:
                return None
            token = queue.popleft()
            self._count -= 1
            if not queue:
                del self._queues[key]
            return token
