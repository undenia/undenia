# SPDX-License-Identifier: Apache-2.0
"""The shared cross-SDK fixtures (sdks/fixtures) agree with this implementation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from undenia.chain import entry_hash_b64
from undenia.client import content_sha256, sanitize_data
from undenia.encoding import sha256_b64url
from undenia.jcs import JcsError, canonicalize_str, number_to_string, parse
from undenia.verify import verify_lines

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"

pytestmark = pytest.mark.skipif(not FIXTURES.is_dir(), reason="sdks/fixtures not present")


def load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_jcs_fixture() -> None:
    data = load("jcs.json")
    for case in data["valid"]:
        canonical = canonicalize_str(parse(case["input"]))
        assert canonical == case["canonical"], case["name"]
        assert sha256_b64url(canonical) == case["sha256"], case["name"]
    for case in data["invalid"]:
        with pytest.raises(JcsError):
            parse(case["input"])
    for case in data["numbers"]:
        assert number_to_string(float(case["literal"])) == case["string"], case["literal"]


def test_entries_fixture() -> None:
    for case in load("entries.json"):
        event = parse(case["event"])
        assert isinstance(event, dict)
        assert canonicalize_str(event) == case["event"]
        assert entry_hash_b64(event) == case["entry_hash"]


def test_declared_fixture() -> None:
    data = load("declared.json")
    for case in data["sanitize"]:
        assert sanitize_data(case["input"]) == case["output"]
    for case in data["content_sha256"]:
        assert content_sha256(case["value"]) == case["sha256"]


def _export_cases() -> list[str]:
    path = FIXTURES / "exports" / "expected.json"
    return sorted(json.loads(path.read_text())) if path.is_file() else []


@pytest.mark.parametrize("name", _export_cases())
def test_export_fixture(name: str) -> None:
    expected = load("exports/expected.json")[name]
    lines = (FIXTURES / "exports" / name).read_bytes().splitlines()
    report = verify_lines(lines, trusted_keys=expected.get("trusted_keys"))
    assert int(report.status) == expected["exit_code"]
    assert sorted({f.code for f in report.all_findings()}) == expected["codes"]
    sensors = report.to_dict()["sensors"]
    assert [{k: s[k] for k in expected["sensors"][0]} for s in sensors] == expected["sensors"]
