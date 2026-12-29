# SPDX-License-Identifier: Apache-2.0
"""The real Aider through a real gateway: nothing it handles is in the export.

Skipped without Aider (``AIDER``) or the gateway binaries
(``UNDENIA_BIN_DIR``). The end-to-end script (``e2e/run.py``) checks what is
recorded; this property test looks for generated prompts and code.
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import harness
import session
from conftest import Setup

# Printable text on one line; the words around it keep a generated value from
# matching a hash or an id. No "/", "!" (Aider commands) at the start.
TEXT = (
    st.text(
        alphabet=st.characters(codec="utf-8", categories=("L", "N", "P", "S", "Zs")),
        min_size=4,
        max_size=40,
    )
    .filter(lambda s: len(s.strip()) >= 4 and "`" not in s)
    .map(lambda s: f"secret {' '.join(s.split())} end")
)


@pytest.mark.gateway
def test_no_content_ever_reaches_the_chain(setup: Setup, tmp_path: Path) -> None:
    secrets: list[str] = []
    runs = itertools.count()

    @settings(
        max_examples=4,
        deadline=None,
        suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
    )
    @given(prompt=TEXT, code=TEXT)
    def one(prompt: str, code: str) -> None:
        setup.provider.comment = code
        work = tmp_path / str(next(runs))
        result = session.run(work, setup.gateway.url, setup.token, prompt)
        assert result.code == 0, result.output
        assert code in result.source
        secrets.extend([prompt, code])

    one()
    export = setup.gateway.export()
    rust, py, output = setup.gateway.verify(export)
    assert rust, output
    assert py, output
    calls = [e for e in harness.events(export) if e["kind"].startswith("llm.")]
    assert len(calls) >= 4 * 4
    assert {e["agent"]["id"] for e in calls} == {"aider-alice"}
    raw = export.read_bytes()
    for value in secrets:
        assert value.encode() not in raw, value
        assert json.dumps(value).encode() not in raw, value
        assert json.dumps(value, ensure_ascii=False).encode() not in raw, value
