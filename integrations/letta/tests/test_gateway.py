# SPDX-License-Identifier: Apache-2.0
"""Letta Code through a real gateway: nothing it handles is in the export.

Skipped without ``letta`` (``LETTA_BIN``) or the gateway binaries
(``UNDENIA_BIN_DIR``). The end-to-end script (``e2e/run.py``) checks what is
recorded; this property test looks for generated prompts, arguments and answers.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import harness
import session
from conftest import Setup

# Printable text on one line; the words around it keep a generated value from
# matching a hash or an id.
TEXT = (
    st.text(
        alphabet=st.characters(codec="utf-8", categories=("L", "N", "P", "S", "Zs")),
        min_size=4,
        max_size=40,
    )
    .filter(lambda s: len(s.strip()) >= 4)
    .map(lambda s: f"secret {' '.join(s.split())} end")
)


@pytest.mark.gateway
def test_no_content_ever_reaches_the_chain(setup: Setup, tmp_path: Path) -> None:
    secrets: list[str] = []
    letta = session.Letta(tmp_path, setup.gateway.url, setup.token)
    assert letta.connect().code == 0
    assert letta.ask("hello", "gpt-4.1", "--new-agent").code == 0
    agent = letta.add_mcp()

    @settings(
        max_examples=4,
        deadline=None,
        suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
    )
    @given(prompt=TEXT, argument=TEXT, answer=TEXT)
    def one(prompt: str, argument: str, answer: str) -> None:
        setup.provider.argument, setup.provider.answer = argument, answer
        result = letta.ask(f"use lookup_invoice_tool {prompt}", "gpt-4.1", "--agent", agent)
        assert result.code == 0, result.output
        assert prompt in str(setup.provider.calls[-1]["messages"])
        secrets.extend([prompt, argument, answer])

    one()
    export = setup.gateway.export()
    rust, py, output = setup.gateway.verify(export)
    assert rust, output
    assert py, output
    calls = [e for e in harness.events(export) if e["kind"].startswith(("llm.", "mcp."))]
    assert len(calls) >= 4 * 6
    assert {e["agent"]["id"] for e in calls} == {"letta-alice"}
    raw = export.read_bytes()
    for value in secrets:
        assert value.encode() not in raw, value
        assert json.dumps(value).encode() not in raw, value
        assert json.dumps(value, ensure_ascii=False).encode() not in raw, value
