# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.fake_dify import State, serve

FIXTURES = Path(__file__).parent / "fixtures"
TOKEN = "ugw1.test-token-for-dify-0001"


@pytest.fixture
def state() -> State:
    return State()


@pytest.fixture
def dify(state: State, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setattr("configure_dify.time.sleep", lambda _s: None)
    monkeypatch.setenv("DIFY_EMAIL", state.email)
    monkeypatch.setenv("DIFY_PASSWORD", state.password)
    monkeypatch.setenv("UNDENIA_TOKEN", TOKEN)
    with serve(state) as url:
        yield url


@pytest.fixture
def export_raw() -> bytes:
    return (FIXTURES / "export-e2e.jsonl").read_bytes()


@pytest.fixture
def plugin_requests() -> list[dict[str, Any]]:
    data: list[dict[str, Any]] = json.loads((FIXTURES / "plugin-requests-0.0.93.json").read_text())
    return data


@pytest.fixture
def otlp_requests() -> list[dict[str, Any]]:
    data: list[dict[str, Any]] = json.loads((FIXTURES / "otlp-dify-1.21.0.json").read_text())
    return data
