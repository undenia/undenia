# SPDX-License-Identifier: Apache-2.0
"""Shared paths and builders for the Collector setup tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import checks

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"


@pytest.fixture(scope="session")
def detect_keys() -> list[str]:
    return checks.receiver_detect_keys(checks.TABLES_RS.read_text())


@pytest.fixture(scope="session")
def undenia_cfg() -> dict[str, Any]:
    return checks.load_yaml(ROOT / "config" / "undenia.yaml")


@pytest.fixture(scope="session")
def whole_traces_cfg() -> dict[str, Any]:
    return checks.load_yaml(ROOT / "config" / "undenia-whole-traces.yaml")


@pytest.fixture(scope="session")
def helm_values() -> dict[str, Any]:
    return checks.load_yaml(ROOT / "helm" / "values.yaml")
