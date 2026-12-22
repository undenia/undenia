# SPDX-License-Identifier: Apache-2.0
"""Fixtures recorded from a real Goose 1.64.0 session through undenia-gateway.

``fixtures/export-goose-1.64.0.json`` holds the events of the export written by
``e2e/run.py`` (digests and the sensor id replaced by placeholders, so the
repository holds no high-entropy strings). ``fixtures/requests-goose-1.64.0.json``
holds what Goose sent to the fake provider, with every message, tool argument
and description replaced by ``<content>``.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).parent.parent


def digest(seed: str) -> str:
    raw = hashlib.sha256(seed.encode()).digest()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def load_events() -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = json.loads((FIXTURES / "export-goose-1.64.0.json").read_text())
    for i, e in enumerate(events):
        e["sensor"] = "01a29e05-7be3-75cf-92d9-302118a29641"
        for k, v in list(e["data"].items()):
            if v == "<digest>":
                e["data"][k] = digest(f"{i}-{k}")
    return events


def to_export(events: list[dict[str, Any]]) -> bytes:
    lines = [json.dumps(e, sort_keys=True) for e in events]
    # A checkpoint line, as in a real export: ignored by the checks.
    lines.insert(1, json.dumps({"type": "checkpoint", "seq": 0, "v": 1}))
    return ("\n".join(lines) + "\n").encode()


@pytest.fixture
def events() -> list[dict[str, Any]]:
    return load_events()


@pytest.fixture
def export_of() -> Callable[[list[dict[str, Any]]], bytes]:
    return to_export


@pytest.fixture
def goose_requests() -> list[dict[str, Any]]:
    data: list[dict[str, Any]] = json.loads((FIXTURES / "requests-goose-1.64.0.json").read_text())
    return data
