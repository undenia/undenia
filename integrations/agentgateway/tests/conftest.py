# SPDX-License-Identifier: Apache-2.0
"""Shared paths and fixtures for the agentgateway setup tests."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

import checks

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
SPANS = FIXTURES / "spans"


def fixture_versions() -> list[str]:
    return sorted({p.name.split("-")[1] for p in SPANS.glob("agentgateway-*.pb")})


def fixture_spans(version: str) -> list[dict[str, Any]]:
    return [
        s
        for p in sorted(SPANS.glob(f"agentgateway-{version}-*.pb"))
        for s in checks.otlp_spans(p.read_bytes())
    ]


@pytest.fixture(scope="session")
def tables_rs() -> str:
    return checks.TABLES_RS.read_text()


@pytest.fixture(scope="session")
def detect_keys(tables_rs: str) -> list[str]:
    return checks.receiver_detect_keys(tables_rs)


@pytest.fixture(scope="session")
def agw_bin() -> str:
    path = os.environ.get("AGW_BIN")
    if not path:
        pytest.skip("AGW_BIN (agentgateway binary) not set")
    return path


@pytest.fixture(scope="session")
def bin_dir() -> Path:
    path = os.environ.get("UNDENIA_BIN_DIR")
    if not path or not (Path(path) / "undenia-gateway").exists():
        pytest.skip("UNDENIA_BIN_DIR (undenia-gateway, undenia-verify) not set")
    return Path(path)
