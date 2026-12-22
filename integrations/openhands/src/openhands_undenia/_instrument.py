# SPDX-License-Identifier: Apache-2.0
"""``instrument()``: record every OpenHands conversation of this process."""

from __future__ import annotations

import functools
import inspect
import os
import threading
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from ._recorder import STRICT_EXEMPT, Recorder

__all__ = ["instrument", "instrument_from_env", "instrumented", "uninstrument"]

_lock = threading.Lock()
_recorder: Recorder | None = None
_original_init: Any = None
_LITELLM_LISTS = (
    "callbacks",
    "success_callback",
    "failure_callback",
    "_async_success_callback",
    "_async_failure_callback",
    "input_callback",
)


def _local_conversation() -> Any:
    from openhands.sdk.conversation.impl.local_conversation import (  # noqa: PLC0415
        LocalConversation,
    )

    return LocalConversation


def _wrap_init(original: Callable[..., None]) -> Callable[..., None]:
    signature = inspect.signature(original)
    names = list(signature.parameters)
    position = names.index("callbacks") - 1 if "callbacks" in names else -1  # minus self

    @functools.wraps(original)
    def __init__(self: Any, *args: Any, **kwargs: Any) -> None:  # noqa: N807 - replaces __init__
        recorder = _recorder
        callback = None
        new_args, new_kwargs = args, kwargs
        if recorder is not None:
            try:
                bound = signature.bind_partial(self, *args, **kwargs).arguments
                callback = recorder.for_conversation(
                    bound.get("conversation_id"), bound.get("agent")
                )
                callbacks = [*(bound.get("callbacks") or []), callback]
                if 0 <= position < len(args):
                    new_args = (*args[:position], callbacks, *args[position + 1 :])
                else:
                    new_kwargs = {**kwargs, "callbacks": callbacks}
            except Exception as exc:
                recorder.error(f"openhands-undenia: attach: {type(exc).__name__}")
                callback, new_args, new_kwargs = None, args, kwargs
        original(self, *new_args, **new_kwargs)
        if callback is not None and recorder is not None:
            try:
                callback.attach(self)
            except Exception as exc:
                recorder.error(f"openhands-undenia: attach: {type(exc).__name__}")

    __init__.__undenia_original__ = original  # type: ignore[attr-defined]
    return __init__


def instrument(
    endpoint: str | None = None,
    *,
    token: str | None = None,
    agent_id: str | None = None,
    record_llm: bool = True,
    auto_attach: bool = True,
    strict: bool = False,
    strict_timeout: float = 2.0,
    strict_exempt: Iterable[str] = STRICT_EXEMPT,
    on_error: Callable[[str], None] | None = None,
    max_clients: int = 256,
    **client_options: Any,
) -> Recorder:
    """Record the OpenHands conversations of this process to Undenia.

    * ``record_llm``: register ``undenia-litellm``'s logger in LiteLLM, which
      OpenHands uses for every model call (``llm.request`` / ``llm.response``);
    * ``auto_attach``: add the recorder's callback to every
      ``LocalConversation`` created afterwards (actions → ``mcp.call``,
      observations → ``mcp.result``). Without it, pass
      ``recorder.for_conversation(...)`` in ``callbacks`` yourself;
    * ``strict``: declare each action before it runs and block it (as an
      OpenHands ``PreToolUse`` hook does) when Undenia does not accept the
      declaration within ``strict_timeout`` seconds. Tools in
      ``strict_exempt`` (``finish``, ``think``) are not gated.

    ``endpoint`` and ``token`` default to ``UNDENIA_ENDPOINT`` and
    ``UNDENIA_TOKEN``. ``agent_id`` replaces the conversation id as the claimed
    agent. Calling it again returns the active recorder unchanged.
    """
    global _recorder, _original_init
    with _lock:
        if _recorder is not None:
            return _recorder
        recorder = Recorder(
            endpoint,
            token=token,
            agent_id=agent_id,
            max_clients=max_clients,
            strict=strict,
            strict_timeout=strict_timeout,
            strict_exempt=strict_exempt,
            on_error=on_error,
            **client_options,
        )
        if record_llm:
            import litellm  # noqa: PLC0415 - heavy, only when recording model calls

            from ._llm import OpenHandsLLMLogger  # noqa: PLC0415 - imports litellm

            logger = OpenHandsLLMLogger(
                recorder,
                endpoint,
                token=token,
                on_error=on_error,
                max_clients=max_clients,
                **client_options,
            )
            litellm.callbacks.append(logger)
            recorder.llm_logger = logger
        if auto_attach:
            cls = _local_conversation()
            original = cls.__init__
            _original_init = getattr(original, "__undenia_original__", original)
            cls.__init__ = _wrap_init(_original_init)
        _recorder = recorder
        return recorder


def instrumented() -> Recorder | None:
    """The active recorder, if :func:`instrument` was called."""
    return _recorder


def uninstrument(timeout: float = 5.0) -> bool:
    """Undo :func:`instrument`: flush and close, restore OpenHands and LiteLLM."""
    global _recorder, _original_init
    with _lock:
        recorder, _recorder = _recorder, None
        original, _original_init = _original_init, None
    if recorder is None:
        return True
    if original is not None:
        _local_conversation().__init__ = original
    logger = recorder.llm_logger
    if logger is not None:
        import litellm  # noqa: PLC0415

        for name in _LITELLM_LISTS:
            items = getattr(litellm, name, None)
            if isinstance(items, list):
                while logger in items:
                    items.remove(logger)
    return recorder.close(timeout)


_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def _flag(env: Mapping[str, str], name: str, default: bool) -> bool:
    value = env.get(name, "").strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    return default


def instrument_from_env(environ: Mapping[str, str] | None = None) -> Recorder:
    """:func:`instrument` configured from environment variables.

    ``UNDENIA_ENDPOINT`` and ``UNDENIA_TOKEN`` (read by the SDK client);
    ``UNDENIA_OPENHANDS_AGENT_ID`` (fixed claimed agent, default: the
    conversation id); ``UNDENIA_OPENHANDS_LLM=false`` to leave model calls
    out; ``UNDENIA_OPENHANDS_AUTO_ATTACH=false`` to attach callbacks yourself;
    ``UNDENIA_OPENHANDS_STRICT=true`` to block actions that cannot be recorded,
    with ``UNDENIA_OPENHANDS_STRICT_TIMEOUT`` seconds (default 2).
    """
    env = os.environ if environ is None else environ
    timeout = env.get("UNDENIA_OPENHANDS_STRICT_TIMEOUT", "").strip()
    return instrument(
        env.get("UNDENIA_ENDPOINT") or None,
        token=env.get("UNDENIA_TOKEN") or None,
        agent_id=env.get("UNDENIA_OPENHANDS_AGENT_ID") or None,
        record_llm=_flag(env, "UNDENIA_OPENHANDS_LLM", True),
        auto_attach=_flag(env, "UNDENIA_OPENHANDS_AUTO_ATTACH", True),
        strict=_flag(env, "UNDENIA_OPENHANDS_STRICT", False),
        strict_timeout=float(timeout) if timeout else 2.0,
    )
