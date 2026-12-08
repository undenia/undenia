# SPDX-License-Identifier: Apache-2.0
"""Lightweight helpers to declare LLM and MCP tool calls from agent code.

No framework dependency: the helpers wrap plain callables (sync or async) and
never let an Undenia failure break the traced call.

>>> client = Client(agent_id="support-bot")                     # doctest: +SKIP
>>> with trace_llm(client, provider="openai", model="gpt-x", request=payload) as call:
...     reply = openai_client.responses.create(**payload)        # doctest: +SKIP
...     call.set_response(reply.model_dump_json(), tokens_in=10, tokens_out=42)
>>> @trace_tool(client, server="filesystem")                     # doctest: +SKIP
... def read_file(path: str) -> str: ...
"""

from __future__ import annotations

import contextlib
import functools
import inspect
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, ParamSpec, TypeVar, cast

from .client import Client
from .encoding import uuid7

__all__ = ["LlmCall", "trace_llm", "trace_tool"]

P = ParamSpec("P")
R = TypeVar("R")


def _safe(fn: Callable[[], object]) -> None:
    # Declaring must never break the agent.
    with contextlib.suppress(Exception):
        fn()


@dataclass
class LlmCall:
    """Handle returned by :func:`trace_llm`; call :meth:`set_response` once."""

    provider: str
    model: str
    request_id: str
    tokens_in: int = 0
    tokens_out: int = 0
    response: object = None
    has_response: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def set_response(self, body: object, *, tokens_in: int = 0, tokens_out: int = 0) -> None:
        """Record the response body (hashed before sending) and token counts."""
        self.response = body
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out
        self.has_response = True


@contextmanager
def trace_llm(
    client: Client,
    *,
    provider: str,
    model: str,
    request: object,
    request_id: str | None = None,
    tokens_in: int = 0,
) -> Iterator[LlmCall]:
    """Declare ``llm.request`` on entry and ``llm.response`` on exit.

    On exception, ``llm.response`` is declared with ``data.error`` set to the
    exception class name (never its message, which may contain user data).
    """
    call = LlmCall(provider, model, request_id or uuid7(), tokens_in=tokens_in)
    _safe(
        lambda: client.llm_request(
            provider=provider,
            model=model,
            request_id=call.request_id,
            body=request,
            tokens_in=tokens_in,
        )
    )
    try:
        yield call
    except BaseException as exc:
        name = type(exc).__name__
        _safe(
            lambda: client.llm_response(
                provider=provider,
                model=model,
                request_id=call.request_id,
                body=b"",
                tokens_in=call.tokens_in,
                tokens_out=0,
                extra={"error": name},
            )
        )
        raise
    _safe(
        lambda: client.llm_response(
            provider=provider,
            model=model,
            request_id=call.request_id,
            body=call.response if call.has_response else b"",
            tokens_in=call.tokens_in,
            tokens_out=call.tokens_out,
            extra=call.extra,
        )
    )


def _arguments(fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]) -> object:
    try:
        bound = inspect.signature(fn).bind(*args, **kwargs)
        bound.apply_defaults()
        return {k: _jsonish(v) for k, v in bound.arguments.items()}
    except (TypeError, ValueError):
        return {
            "args": [_jsonish(a) for a in args],
            "kwargs": {k: _jsonish(v) for k, v in kwargs.items()},
        }


def _jsonish(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float, str, bytes)):
        return value
    if isinstance(value, dict):
        return {str(k): _jsonish(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonish(v) for v in value]
    return repr(value)


def trace_tool(
    client: Client, *, server: str, tool: str | None = None
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Decorator declaring ``mcp.call`` / ``mcp.result`` around a tool function.

    Arguments and result are hashed (SHA-256 of their canonical JSON form);
    only the hashes leave the process. Works for sync and ``async`` functions.
    """

    def decorate(fn: Callable[P, R]) -> Callable[P, R]:
        name = tool or fn.__name__

        def before(args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[str, object]:
            call_id = uuid7()
            arguments = _arguments(fn, args, kwargs)
            _safe(
                lambda: client.mcp_call(server=server, tool=name, call_id=call_id, args=arguments)
            )
            return call_id, arguments

        def after(call_id: str, arguments: object, result: object, error: str | None) -> None:
            extra = {"error": error} if error else None
            _safe(
                lambda: client.mcp_result(
                    server=server,
                    tool=name,
                    call_id=call_id,
                    args=arguments,
                    result=_jsonish(result),
                    extra=extra,
                )
            )

        if inspect.iscoroutinefunction(fn):
            async_fn = cast(Callable[..., Awaitable[Any]], fn)

            @functools.wraps(fn)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                call_id, arguments = before(args, kwargs)
                try:
                    result = await async_fn(*args, **kwargs)
                except BaseException as exc:
                    after(call_id, arguments, None, type(exc).__name__)
                    raise
                after(call_id, arguments, result, None)
                return result

            return cast(Callable[P, R], async_wrapper)

        @functools.wraps(fn)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            call_id, arguments = before(args, dict(kwargs))
            try:
                result = fn(*args, **kwargs)
            except BaseException as exc:
                after(call_id, arguments, None, type(exc).__name__)
                raise
            after(call_id, arguments, result, None)
            return result

        return wrapper

    return decorate
