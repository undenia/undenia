# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures: a fake provider behind a real undenia-gateway."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "e2e"))

import fake_provider  # noqa: E402
import harness  # noqa: E402
import session  # noqa: E402

PROVIDER_KEY = "provider-key-TEST-0085"


@dataclass
class Setup:
    """A running gateway, its provider and a token."""

    gateway: harness.Gateway
    provider: fake_provider.Server
    token: str


@pytest.fixture
def setup() -> Iterator[Setup]:
    bins = harness.bin_dir()
    if bins is None:
        pytest.skip("undenia-gateway / undenia-verify not built (set UNDENIA_BIN_DIR)")
    if session.aider() is None:
        pytest.skip("aider not installed (set AIDER)")
    port = harness.free_port()
    provider = fake_provider.start(port, PROVIDER_KEY)
    gateway = harness.Gateway(bins, port, PROVIDER_KEY)
    token = gateway.token("aider-alice")
    with gateway:
        yield Setup(gateway, provider, token)
    gateway.cleanup()
    provider.shutdown()
