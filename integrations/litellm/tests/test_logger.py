# SPDX-License-Identifier: Apache-2.0
"""The logger against a real LiteLLM, with mocked provider responses (no network)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Iterator
from typing import Any

import litellm
import pytest
from undenia.client import Client, content_sha256

import undenia_litellm
from undenia_litellm import UndeniaLogger, logger_from_env

from .conftest import MemoryTransport
from .payloads import completion, mcp

PROMPT = "summarise the payroll file for alice"
ANSWER = "alice earns ZQXSALARY monthly"


def _wait(transport: MemoryTransport, count: int, timeout: float = 5.0) -> list[dict[str, Any]]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events = transport.events
        if len(events) >= count:
            return events
        time.sleep(0.02)
    return transport.events


_CALLBACK_LISTS = (
    "callbacks",
    "input_callback",
    "success_callback",
    "failure_callback",
    "_async_success_callback",
    "_async_failure_callback",
)


def _install(instance: UndeniaLogger | None) -> None:
    # LiteLLM copies `callbacks` into its internal lists on first use, so a
    # test that swaps the logger must reset all of them.
    for name in _CALLBACK_LISTS:
        setattr(litellm, name, [])
    if instance is not None:
        litellm.callbacks = [instance]


@pytest.fixture
def logger(factory: Any) -> Iterator[UndeniaLogger]:
    instance = UndeniaLogger(client_factory=factory, default_agent_id="tests")
    _install(instance)
    yield instance
    _install(None)
    instance.close(timeout=1.0)


def _messages() -> list[dict[str, str]]:
    return [{"role": "user", "content": PROMPT}]


def _assert_no_content(transport: MemoryTransport) -> None:
    wire = b"".join(transport.lines)
    for secret in (b"payroll", b"alice", b"ZQXSALARY"):
        assert secret not in wire


def test_sync_completion(logger: UndeniaLogger, transport: MemoryTransport) -> None:
    reply = litellm.completion(model="gpt-4o-mini", messages=_messages(), mock_response=ANSWER)
    logger.flush()
    events = _wait(transport, 2)
    assert [e["kind"] for e in events] == ["llm.request", "llm.response"]
    req, resp = events
    assert req["type"] == "declared"
    assert req["agent"] == {"id": "tests", "name": "tests"}
    assert req["data"]["provider"] == "openai"
    assert req["data"]["model"] == "gpt-4o-mini"
    assert req["data"]["request_id"] == resp["data"]["request_id"] != ""
    assert req["data"]["body_sha256"] == content_sha256(_messages())
    assert req["data"]["via"]["name"] == "litellm"
    assert resp["data"]["body_sha256"] == content_sha256(reply.model_dump(mode="json"))
    assert resp["data"]["tokens_out"] > 0
    assert "error" not in resp["data"]
    _assert_no_content(transport)
    stats = logger.stats
    assert stats.calls_recorded == 1 and stats.clients == 1 and stats.sent == 2


def test_async_completion_and_stream(logger: UndeniaLogger, transport: MemoryTransport) -> None:
    async def run() -> None:
        await litellm.acompletion(model="gpt-4o-mini", messages=_messages(), mock_response=ANSWER)
        stream = await litellm.acompletion(
            model="gpt-4o-mini", messages=_messages(), mock_response=ANSWER, stream=True
        )
        async for _ in stream:
            pass
        await asyncio.sleep(0.3)

    asyncio.run(run())
    events = _wait(transport, 4)
    kinds = [e["kind"] for e in events]
    assert kinds.count("llm.request") == 2 and kinds.count("llm.response") == 2
    assert any(e["data"].get("stream") is True for e in events)
    _assert_no_content(transport)


def test_failure(logger: UndeniaLogger, transport: MemoryTransport) -> None:
    with pytest.raises(litellm.RateLimitError):
        litellm.completion(
            model="gpt-4o-mini",
            messages=_messages(),
            mock_response=litellm.RateLimitError(
                message="quota exceeded for alice", llm_provider="openai", model="gpt-4o-mini"
            ),
        )
    events = _wait(transport, 2)
    assert [e["kind"] for e in events] == ["llm.request", "llm.response"]
    resp = events[1]["data"]
    assert resp["error"] == "RateLimitError"
    assert resp["error_code"] == "429"
    assert resp["body_sha256"] == content_sha256(b"")
    _assert_no_content(transport)


def test_embedding_against_local_provider(
    logger: UndeniaLogger, transport: MemoryTransport, fake_openai: str
) -> None:
    litellm.embedding(
        model="openai/text-embedding-3-small",
        input=["alice payroll"],
        api_base=fake_openai,
        api_key="test-key-not-real",
    )
    events = _wait(transport, 2)
    assert [e["kind"] for e in events] == ["llm.request", "llm.response"]
    assert events[0]["data"]["body_sha256"] == content_sha256(["alice payroll"])
    assert events[0]["data"]["call_type"] == "embedding"
    assert events[0]["data"]["api_host"].startswith("127.0.0.1:")
    assert b"test-key-not-real" not in b"".join(transport.lines)
    _assert_no_content(transport)


def test_completion_against_local_provider(
    logger: UndeniaLogger, transport: MemoryTransport, fake_openai: str
) -> None:
    litellm.completion(
        model="openai/gpt-4o-mini",
        messages=_messages(),
        api_base=fake_openai,
        api_key="test-key-not-real",
    )
    events = _wait(transport, 2)
    assert events[1]["data"]["tokens_in"] == 5 and events[1]["data"]["tokens_out"] == 2
    assert b"test-key-not-real" not in b"".join(transport.lines)
    _assert_no_content(transport)


def test_mcp_payload_through_hooks(logger: UndeniaLogger, transport: MemoryTransport) -> None:
    payload = mcp()
    asyncio.run(logger.async_log_success_event({"standard_logging_object": payload}, None, 0, 0))
    events = _wait(transport, 2)
    assert [e["kind"] for e in events] == ["mcp.call", "mcp.result"]
    assert events[0]["agent"]["id"] == "billing-bot"
    assert events[1]["data"]["server"] == "filesystem"
    assert b"payroll" not in b"".join(transport.lines)


def test_duplicates_and_missing_payload_are_skipped(
    logger: UndeniaLogger, transport: MemoryTransport
) -> None:
    kwargs = {"standard_logging_object": completion()}
    logger.log_success_event(kwargs, None, 0, 0)
    asyncio.run(logger.async_log_success_event(kwargs, None, 0, 0))
    logger.log_failure_event({}, None, 0, 0)
    asyncio.run(logger.async_log_failure_event("not a dict", None, 0, 0))
    _wait(transport, 2)
    time.sleep(0.1)
    stats = logger.stats
    assert len(transport.events) == 2
    assert stats.duplicates_skipped == 1
    assert stats.calls_without_payload == 2


def test_payload_without_id_is_recorded_each_time(
    logger: UndeniaLogger, transport: MemoryTransport
) -> None:
    kwargs = {"standard_logging_object": completion(id=None)}
    logger.log_success_event(kwargs, None, 0, 0)
    logger.log_success_event(kwargs, None, 0, 0)
    assert len(_wait(transport, 4)) == 4


def test_one_client_per_agent_and_eviction(transport: MemoryTransport, factory: Any) -> None:
    logger = UndeniaLogger(client_factory=factory, max_clients=2)
    for i in range(4):
        payload = completion(id=f"c{i}")
        payload["metadata"]["user_api_key_alias"] = f"agent-{i}"
        logger.log_success_event({"standard_logging_object": payload}, None, 0, 0)
    events = _wait(transport, 8)
    assert {e["agent"]["id"] for e in events} == {f"agent-{i}" for i in range(4)}
    time.sleep(0.3)
    stats = logger.stats
    assert stats.clients == 2
    assert stats.sent == 8
    assert logger.close(timeout=1.0)
    assert logger.stats.clients == 0 and logger.stats.sent == 8


def test_seen_ids_are_bounded(transport: MemoryTransport, factory: Any) -> None:
    logger = UndeniaLogger(client_factory=factory)
    for i in range(4100):
        logger._first_time(f"id-{i}")
    assert len(logger._seen) == 4096
    assert logger._first_time("id-0")


def test_errors_never_reach_litellm(factory: Any) -> None:
    seen: list[str] = []

    def boom(agent_id: str, agent_name: str) -> Client:
        raise RuntimeError("cannot connect to /run/undenia with secret")

    logger = UndeniaLogger(client_factory=boom, on_error=seen.append)
    logger.log_success_event({"standard_logging_object": completion()}, None, 0, 0)
    assert seen == ["undenia-litellm: RuntimeError"]
    assert logger.stats.errors == 1
    assert logger.stats.last_error == "undenia-litellm: RuntimeError"

    def broken_callback(message: str) -> None:
        raise ValueError(message)

    quiet = UndeniaLogger(client_factory=boom, on_error=broken_callback)
    quiet.log_success_event({"standard_logging_object": completion()}, None, 0, 0)
    assert quiet.stats.errors == 1


def test_litellm_still_answers_when_undenia_fails() -> None:
    def boom(agent_id: str, agent_name: str) -> Client:
        raise OSError("sensor down")

    logger = UndeniaLogger(client_factory=boom)
    _install(logger)
    try:
        reply = litellm.completion(model="gpt-4o-mini", messages=_messages(), mock_response="ok")
    finally:
        _install(None)
    assert reply.choices[0].message.content == "ok"


def test_invalid_configuration() -> None:
    with pytest.raises(ValueError, match="unknown agent sources"):
        UndeniaLogger(agent_from=["key_alias", "email"])
    with pytest.raises(ValueError, match="default_agent_id"):
        UndeniaLogger(default_agent_id="")
    with pytest.raises(ValueError, match="max_clients"):
        UndeniaLogger(max_clients=0)


def test_default_factory_uses_endpoint(tmp_path: Any) -> None:
    sock = tmp_path / "sdk.sock"
    logger = UndeniaLogger(f"unix://{sock}", timeout=0.1, max_retries=0)
    logger.log_success_event({"standard_logging_object": completion()}, None, 0, 0)
    assert logger.stats.clients == 1
    logger.close(timeout=0.5)
    assert logger.stats.queued == 2


def test_logger_from_env() -> None:
    logger = logger_from_env(
        {
            "UNDENIA_ENDPOINT": "https://gateway.example.com",
            "UNDENIA_TOKEN": "t",
            "UNDENIA_LITELLM_AGENT_FROM": "team_alias, end_user",
            "UNDENIA_LITELLM_DEFAULT_AGENT": "proxy-eu",
        }
    )
    assert logger._agent_from == ("team_alias", "end_user")
    assert logger._default_agent_id == "proxy-eu"
    assert logger._endpoint == "https://gateway.example.com"
    default = logger_from_env({})
    assert default._agent_from == ("key_alias", "team_alias", "user_id", "end_user")
    assert default._endpoint is None


def test_proxy_handler_instance_is_lazy_and_shared(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(undenia_litellm, "_instance", None)
    monkeypatch.setenv("UNDENIA_LITELLM_DEFAULT_AGENT", "from-env")
    first = undenia_litellm.proxy_handler_instance
    assert isinstance(first, UndeniaLogger)
    assert first is undenia_litellm.proxy_handler_instance
    assert first._default_agent_id == "from-env"
    assert undenia_litellm.ConnectorStats is not None
    with pytest.raises(AttributeError):
        _ = undenia_litellm.nope


def test_proxy_resolves_the_callback_by_name() -> None:
    from litellm.proxy.types_utils.utils import get_instance_fn

    assert isinstance(get_instance_fn("undenia_litellm.proxy_handler_instance"), UndeniaLogger)


def test_concurrent_calls(logger: UndeniaLogger, transport: MemoryTransport) -> None:
    def call(i: int) -> None:
        payload = completion(id=f"t{i}")
        logger.log_success_event({"standard_logging_object": payload}, None, 0, 0)

    threads = [threading.Thread(target=call, args=(i,)) for i in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    events = _wait(transport, 100)
    assert len(events) == 100
    assert len({e["data"]["request_id"] for e in events}) == 50
    assert json.dumps(events).count("billing-bot") >= 100
