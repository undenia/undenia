# SPDX-License-Identifier: Apache-2.0
"""VoltAgent's spans through a real undenia-gateway, verified.

Needs the ``undenia-gateway`` and ``undenia-verify`` binaries (``cargo build
-p undenia-gateway -p undenia-verify``, or ``UNDENIA_BIN_DIR``); skipped
without them. The captured fixtures are replayed and every hash recomputed;
the app runs live; a property test runs it on generated content and looks for
it in the export. Both verifiers must say ``intact``.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import fake_provider
import harness
import spans
from conftest import SERVICE, run_app
from spans import SpanData
from test_fixtures import MODEL_CALLS, TOOLS

pytestmark = pytest.mark.gateway
HASHES = {
    "llm.request": ("body_sha256", "request"),
    "llm.response": ("body_sha256", "response"),
    "mcp.call": ("args_sha256", "args"),
    "mcp.result": ("result_sha256", "result"),
}


@pytest.fixture
def gateway(bins: Path) -> Iterator[harness.Gateway]:
    gw = harness.Gateway(bins)
    with gw:
        yield gw
    gw.cleanup()


def verified(gw: harness.Gateway) -> tuple[list[dict[str, Any]], bytes]:
    export = gw.export()
    rust, py, output = gw.verify(export)
    assert rust, output
    assert py, output
    return harness.events(export), export.read_bytes()


def by_agent(evts: list[dict[str, Any]], agent: str) -> list[dict[str, Any]]:
    return [e for e in harness.declared(evts) if e["agent"]["id"] == agent]


def check_events(mine: list[dict[str, Any]], service: str) -> None:
    for kind in ("llm.request", "llm.response"):
        found = Counter(e["data"]["declared_agent_id"] for e in mine if e["kind"] == kind)
        assert found == MODEL_CALLS, kind
    for kind in ("mcp.call", "mcp.result"):
        calls = Counter(
            (e["data"]["declared_agent_id"], e["data"]["tool"]) for e in mine if e["kind"] == kind
        )
        assert calls == TOOLS, kind
    for e in mine:
        d = e["data"]
        assert d["convention"] == "vercel_ai"
        assert d["via"]["name"] == service
        assert "error_message" not in d
        if e["kind"].startswith("mcp."):
            assert d["server"] == f"{service}:local"
    failed = [e["data"] for e in mine if e["data"].get("error")]
    assert {(d.get("tool"), d.get("model")) for d in failed} == {
        ("charge_card", None),
        (None, "always-fails"),
    }


def check_hashes(mine: list[dict[str, Any]], source: dict[str, SpanData]) -> None:
    for e in mine:
        span = source[e["data"]["span_id"]]
        key, part = HASHES[e["kind"]]
        assert e["data"][key] == span.hash(part), (e["kind"], e["data"])
        if e["kind"] in {"llm.response", "mcp.result"}:
            assert ("error" in e["data"]) == span.error


def test_captured_fixtures_become_verified_evidence(gateway: harness.Gateway) -> None:
    for capture in spans.CAPTURES:
        token = gateway.token(capture)
        for path in sorted((spans.FIXTURES / capture).glob("*.pb")):
            status, _ = gateway.send(token, path.read_bytes())
            assert status == 200, path
    evts, raw = verified(gateway)
    assert b"MARK" not in raw
    for capture in spans.CAPTURES:
        mine = by_agent(evts, capture)
        check_events(mine, spans.service(capture))
        check_hashes(mine, {s.span_id.hex(): s for s in spans.load(capture)})


def test_the_app_through_the_gateway(
    gateway: harness.Gateway, provider: fake_provider.Server
) -> None:
    token = gateway.token("invoice-app")
    code, _, _, log = run_app(provider, gateway.url, token)
    assert code == 0, log
    evts, raw = verified(gateway)
    for mark in ("CANARY-", "alice", token):
        assert mark.encode() not in raw
    check_events(by_agent(evts, "invoice-app"), SERVICE)


# The spaces keep a generated value from ever matching a hash or an id.
TEXT = (
    st.text(
        alphabet=st.characters(codec="utf-8", exclude_categories=("Cs", "Cc")),
        min_size=4,
        max_size=40,
    )
    .filter(lambda s: len(s.strip()) >= 4)
    .map(lambda s: f"secret {s.strip()} end")
)
TURNS = st.lists(
    st.fixed_dictionaries({"prompt": TEXT, "system": TEXT, "result": TEXT}), min_size=4, max_size=4
)


def test_no_content_ever_reaches_the_chain(
    gateway: harness.Gateway, provider: fake_provider.Server, tmp_path: Path
) -> None:
    token = gateway.token("property")
    secrets: list[str] = []

    @settings(
        max_examples=4,
        deadline=None,
        suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
    )
    @given(turns=TURNS, answer=TEXT, note=TEXT)
    def one(turns: list[dict[str, str]], answer: str, note: str) -> None:
        provider.state.update(answer=answer, args={"customer": "alice", "note": note})
        path = tmp_path / "turns.jsonl"
        path.write_text("".join(json.dumps(t) + "\n" for t in turns))
        code, _, _, log = run_app(provider, gateway.url, token, APP_REPEAT=str(path))
        assert code == 0, log
        secrets.extend([answer, note, *(v for t in turns for v in t.values())])

    one()
    evts, raw = verified(gateway)
    assert len(by_agent(evts, "property")) >= 4 * 4 * 6
    for value in secrets:
        assert value.encode() not in raw, value
        assert json.dumps(value).encode() not in raw, value
        assert json.dumps(value, ensure_ascii=False).encode() not in raw, value
