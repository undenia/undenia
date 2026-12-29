# SPDX-License-Identifier: Apache-2.0
"""The shipped configuration, read as Aider reads it."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

import session


def test_every_model_goes_through_the_gateway() -> None:
    config = yaml.safe_load(session.CONFIG.read_text())
    assert config["openai-api-base"].endswith("/openai/v1")
    # Aider sends "openai/..." models to openai-api-base, others elsewhere.
    models = {key: value for key, value in config.items() if key.endswith("model")}
    assert set(models) == {"model", "weak-model"}
    assert all(value.startswith("openai/") for value in models.values())
    assert config["analytics-disable"] is True


def test_no_key_in_the_file() -> None:
    config = yaml.safe_load(session.CONFIG.read_text())
    assert not [key for key in config if "key" in key or "token" in key]


def test_the_gateway_of_a_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = yaml.safe_load(session.config("http://127.0.0.1:1"))
    assert config["openai-api-base"] == "http://127.0.0.1:1/openai/v1"
    broken = tmp_path / "aider.conf.yml"
    broken.write_text("model: x\n")
    monkeypatch.setattr(session, "CONFIG", broken)
    with pytest.raises(RuntimeError, match="not found once"):
        session.config("http://127.0.0.1:1")
