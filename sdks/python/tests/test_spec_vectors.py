# SPDX-License-Identifier: Apache-2.0
"""Official test vectors from spec/vectors (SPEC.md: every implementation MUST pass them).

The vectors are produced alongside the reference implementation. This test
runs whatever is present and is skipped while the directory is empty. It
understands the following layout:

* ``spec/vectors/*.jsonl`` — exports to verify;
* ``spec/vectors/expected.json`` — a mapping from file name (with or without
  extension) to an object with any of ``exit_code``, ``status`` ("ok",
  "incomplete", "tampered", "error"), ``entry_hashes`` (list of base64url, one
  per event line in order) and ``trusted_keys`` (sensor -> [key]).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from undenia.chain import entry_hash_b64
from undenia.jcs import parse
from undenia.verify import verify_lines

VECTORS = Path(__file__).resolve().parents[3] / "spec" / "vectors"


def _expected() -> dict[str, Any]:
    path = VECTORS / "expected.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _cases() -> list[Path]:
    return sorted(VECTORS.glob("*.jsonl")) if VECTORS.is_dir() else []


def _lookup(expected: dict[str, Any], path: Path) -> dict[str, Any] | None:
    for key in (path.name, path.stem):
        entry = expected.get(key)
        if isinstance(entry, dict):
            return entry
    return None


@pytest.mark.skipif(not _cases(), reason="spec/vectors has no vectors yet")
@pytest.mark.parametrize("path", _cases(), ids=lambda p: p.name)
def test_spec_vector(path: Path) -> None:
    entry = _lookup(_expected(), path)
    if entry is None:
        pytest.skip(f"no expectation for {path.name} in expected.json")
    lines = path.read_bytes().splitlines()
    report = verify_lines(lines, trusted_keys=entry.get("trusted_keys"))
    if "exit_code" in entry:
        assert int(report.status) == entry["exit_code"]
    if "status" in entry:
        assert report.status.name.lower() == entry["status"]
    if "entry_hashes" in entry:
        hashes = []
        for line in lines:
            record = parse(line)
            if isinstance(record, dict) and "type" not in record:
                hashes.append(entry_hash_b64(record))
        assert hashes == entry["entry_hashes"]
