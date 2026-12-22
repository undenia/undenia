# SPDX-License-Identifier: Apache-2.0
"""Model calls: undenia-litellm's logger, with the agent of the OpenHands conversation.

OpenHands calls models through LiteLLM, so ``undenia_litellm.UndeniaLogger``
records them. This subclass only tells it which conversation made the call:
OpenHands runs each LLM call of a conversation with that conversation's id as
``session_id`` in its call context (a context variable that LiteLLM copies into
its logging thread) and sends it as the ``x-litellm-session-id`` header.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from undenia.client import Client
from undenia_litellm import UndeniaLogger

from ._recorder import current_session_id

if TYPE_CHECKING:
    from ._recorder import Recorder

__all__ = ["OpenHandsLLMLogger", "session_from_kwargs"]

SESSION_HEADER = "x-litellm-session-id"


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def session_from_kwargs(kwargs: Mapping[str, Any]) -> str | None:
    """The OpenHands conversation id sent with a LiteLLM call, if any."""
    candidates = (
        _mapping(kwargs.get("extra_headers")),
        _mapping(_mapping(kwargs.get("optional_params")).get("extra_headers")),
        _mapping(
            _mapping(_mapping(kwargs.get("additional_args")).get("complete_input_dict")).get(
                "extra_headers"
            )
        ),
    )
    for headers in candidates:
        for key, value in headers.items():
            if (
                isinstance(key, str)
                and key.lower() == SESSION_HEADER
                and isinstance(value, str)
                and value.strip()
            ):
                return value.strip()
    return None


class OpenHandsLLMLogger(UndeniaLogger):  # type: ignore[misc]
    """``UndeniaLogger`` whose claimed agent is the OpenHands conversation.

    The agent id and name come from the :class:`~openhands_undenia.Recorder`,
    so model calls and tool calls of one conversation share one agent.
    """

    def __init__(
        self,
        recorder: Recorder,
        endpoint: str | None = None,
        *,
        token: str | None = None,
        on_error: Callable[[str], None] | None = None,
        max_clients: int = 256,
        **client_options: Any,
    ) -> None:
        self._recorder = recorder
        self._client_endpoint = endpoint
        self._client_token = token
        self._client_on_error = on_error
        self._client_extra = client_options
        super().__init__(
            endpoint,
            token=token,
            agent_from=("request_metadata",),
            default_agent_id=recorder.identity(None)[0],
            max_clients=max_clients,
            client_factory=self._make_client,
            on_error=on_error,
        )

    def _make_client(self, agent_id: str, agent_name: str) -> Client:
        return Client(
            self._client_endpoint,
            agent_id=agent_id,
            agent_name=self._recorder.name_of(agent_id) or agent_name,
            token=self._client_token,
            on_error=self._client_on_error,
            **self._client_extra,
        )

    def _with_agent(self, kwargs: Any) -> Any:
        """A shallow copy of LiteLLM's kwargs naming the conversation's agent."""
        try:
            if not isinstance(kwargs, Mapping):
                return kwargs
            session = current_session_id() or session_from_kwargs(kwargs)
            agent_id, _ = self._recorder.identity(session)
            params = dict(_mapping(kwargs.get("litellm_params")))
            metadata = dict(_mapping(params.get("metadata")))
            metadata["undenia_agent_id"] = agent_id
            params["metadata"] = metadata
        except Exception as exc:
            self._recorder.error(f"openhands-undenia: llm: {type(exc).__name__}")
            return kwargs
        return {**kwargs, "litellm_params": params}

    def log_success_event(
        self, kwargs: Any, response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        super().log_success_event(self._with_agent(kwargs), response_obj, start_time, end_time)

    async def async_log_success_event(
        self, kwargs: Any, response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        await super().async_log_success_event(
            self._with_agent(kwargs), response_obj, start_time, end_time
        )

    def log_failure_event(
        self, kwargs: Any, response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        super().log_failure_event(self._with_agent(kwargs), response_obj, start_time, end_time)

    async def async_log_failure_event(
        self, kwargs: Any, response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        await super().async_log_failure_event(
            self._with_agent(kwargs), response_obj, start_time, end_time
        )
