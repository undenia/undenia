# SPDX-License-Identifier: Apache-2.0
"""``undenia-verify-py``: exit codes and output."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from undenia.cli import main

from conftest import Export, build_export


def write(tmp_path: Path, export: Export, name: str = "export.jsonl") -> Path:
    path = tmp_path / name
    path.write_text("\n".join(export.lines()) + "\n", encoding="utf-8")
    return path


def test_intact_and_json(
    tmp_path: Path, export10: Export, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write(tmp_path, export10)
    assert main([str(path)]) == 0
    assert "INTACT" in capsys.readouterr().out
    keys = tmp_path / "keys.json"
    entry = {"key": export10.public_key, "from_seq": 0, "until_seq": None}
    keys.write_text(json.dumps({"v": 2, "sensors": {export10.sensor: [entry]}}))
    assert main([str(path), "--json", "--keys", str(keys)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "intact"
    assert report["key_source"] == "pinned"
    # A version 1 keys file has no validity periods: reported as legacy.
    keys.write_text(json.dumps({"sensors": {export10.sensor: [export10.public_key]}}))
    assert main([str(path), "--json", "--keys", str(keys)]) == 0
    assert json.loads(capsys.readouterr().out)["key_source"] == "pinned_legacy"
    assert main([str(path), "--key", f"{export10.sensor}={export10.public_key}"]) == 0
    capsys.readouterr()


def test_incomplete_tampered_and_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(write(tmp_path, build_export(4, checkpoints_at=[1])))]) == 1
    export = build_export(4, checkpoints_at=[3])
    export.records[1]["data"]["pid"] = 1
    assert main([str(write(tmp_path, export))]) == 2
    assert main([str(tmp_path / "missing.jsonl")]) == 3
    (tmp_path / "empty.jsonl").write_text("\n\n")
    assert main([str(tmp_path / "empty.jsonl")]) == 3
    (tmp_path / "bad.jsonl").write_text("{oops\n")
    assert main([str(tmp_path / "bad.jsonl")]) == 2
    capsys.readouterr()


def test_bad_arguments(
    tmp_path: Path, export10: Export, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write(tmp_path, export10)
    assert main([str(path), "--key", "nonsense"]) == 3
    assert main([str(path), "--key", f"{export10.sensor}=abc"]) == 3
    assert main([str(path), "--keys", str(tmp_path / "absent.json")]) == 3
    (tmp_path / "bad-keys.json").write_text("[]")
    assert main([str(path), "--keys", str(tmp_path / "bad-keys.json")]) == 3
    assert main([str(path), "--max-findings", "-1"]) == 3
    assert main([]) == 3
    assert main(["--version"]) == 0
    capsys.readouterr()


def test_stdin(
    export10: Export, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data = ("\n".join(export10.lines()) + "\n").encode()

    class FakeStdin:
        buffer = io.BytesIO(data)

    monkeypatch.setattr(sys, "stdin", FakeStdin())
    assert main(["-"]) == 0
    capsys.readouterr()
