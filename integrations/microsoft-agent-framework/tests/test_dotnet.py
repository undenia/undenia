# SPDX-License-Identifier: Apache-2.0
"""Microsoft Agent Framework for .NET (Microsoft.Agents.AI): its spans, through the receiver.

The .NET app of ``dotnet/`` runs the five cases of ``e2e/app.py`` with the
chat client and the agent instrumented by ``UseOpenTelemetry`` (sensitive
data on) and the OTLP/HTTP exporter pointed at the gateway. Its captured
spans (``tests/fixtures-dotnet/``) are checked here and replayed through a
real gateway; with ``UNDENIA_DOTNET_APP`` (the built ``InvoiceAgent.dll``)
the app also runs live through the gateway's LLM proxy and OTLP receiver.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import app
import fake_provider
import harness
import pytest
from undenia.client import content_sha256

from spans import DOTNET_FIXTURES, SpanData, load
from test_fixtures import mark

VERSIONS = sorted(p.name for p in DOTNET_FIXTURES.iterdir() if p.is_dir())
REQUEST_CONTENT = ("gen_ai.input.messages", "gen_ai.system_instructions", "gen_ai.tool.definitions")
RESPONSE_CONTENT = ("gen_ai.output.messages",)
EMPTY = content_sha256(b"")


def op(spans: list[SpanData], name: str) -> list[SpanData]:
    return [s for s in spans if s.attrs.get("gen_ai.operation.name") == name]


def documented_hash(span: SpanData, keys: tuple[str, ...]) -> str:
    attrs = {k: span.attrs[k] for k in keys if k in span.attrs}
    return content_sha256({"attributes": attrs, "events": []}) if attrs else EMPTY


def test_a_release_is_covered() -> None:
    assert VERSIONS
    for v in VERSIONS:
        versions = json.loads((DOTNET_FIXTURES / v / "versions.json").read_text())
        assert versions["Microsoft.Agents.AI"] == v


@pytest.mark.parametrize("version", VERSIONS)
def test_spans(version: str) -> None:
    spans = load(version, DOTNET_FIXTURES)
    # The scope is the source name given to UseOpenTelemetry.
    assert {s.scope for s in spans} == {"InvoiceApp"}
    chats, tools, agents = op(spans, "chat"), op(spans, "execute_tool"), op(spans, "invoke_agent")
    assert (len(chats), len(tools), len(agents)) == (9, 4, 5)
    for s in agents:
        assert s.name == f"invoke_agent {app.AGENT_NAME}({app.AGENT_ID})"
        assert s.attrs["gen_ai.agent.id"] == app.AGENT_ID
        assert s.attrs["gen_ai.agent.name"] == app.AGENT_NAME
    for s in [*chats, *tools]:
        # Model and tool spans carry no agent identity, but are children of
        # the agent span (streamed runs too).
        assert "gen_ai.agent.id" not in s.attrs
        assert any(a.span_id == s.parent_span_id for a in agents), s.name
    for s in chats:
        assert s.attrs["gen_ai.provider.name"] == "openai"
        assert "gen_ai.input.messages" in s.attrs
        assert "gen_ai.system_instructions" in s.attrs
    streamed = [s for s in chats if s.attrs.get("gen_ai.request.stream")]
    assert len(streamed) == 2
    failed = [s for s in chats if s.error]
    assert [s.attrs["gen_ai.request.model"] for s in failed] == [fake_provider.FAILING_MODEL]
    assert failed[0].attrs["error.type"] == "System.ClientModel.ClientResultException"
    for s in tools:
        assert s.attrs["gen_ai.tool.call.id"].startswith("call_maf_")
        args = json.loads(s.attrs["gen_ai.tool.call.arguments"])
        assert args == {"query": mark(fake_provider.TOOL_ARGS["query"])}
    ok = [s for s in tools if not s.error]
    assert len(ok) == 3
    for s in ok:
        # The .NET instrumentation writes the result as JSON.
        assert json.loads(s.attrs["gen_ai.tool.call.result"]).startswith(mark(app.TOOL_RESULT))
    bad = next(s for s in tools if s.error)
    assert bad.attrs["gen_ai.tool.name"] == "charge_card"
    assert bad.attrs["error.type"] == "System.InvalidOperationException"
    # Gap: a failed tool call carries the result "null" instead of none.
    assert bad.attrs["gen_ai.tool.call.result"] == "null"


@pytest.mark.parametrize("version", VERSIONS)
def test_fixtures_hold_no_content_key_or_local_path(version: str) -> None:
    for path in (DOTNET_FIXTURES / version).glob("*.pb"):
        raw = path.read_bytes()
        for needle in (b"CANARY-", b"fixture-key", b"capture-token", b"Bearer", b"/home/"):
            assert needle not in raw, (path.name, needle)


Replayed = tuple[Path, list[dict[str, Any]], tuple[bool, bool, str]]


@pytest.fixture(scope="module")
def replayed(bins: Path) -> Iterator[Replayed]:
    gw = harness.Gateway(bins)
    with gw:
        for version in VERSIONS:
            token = gw.token(f"dotnet-{version}")
            for path in sorted((DOTNET_FIXTURES / version).glob("*.pb")):
                status, body = gw.send(token, path.read_bytes())
                assert status == 200, (path, body)
    export = gw.export()
    result = gw.verify(export)
    yield export, harness.events(export), result
    gw.cleanup()


@pytest.mark.gateway
@pytest.mark.parametrize("version", VERSIONS)
def test_replayed_through_the_gateway(replayed: Replayed, version: str) -> None:
    export, evts, (rust, py, output) = replayed
    assert rust, output
    assert py, output
    raw = export.read_bytes()
    for needle in ("MARK", "alice", "invoice 77", "password", "tersely"):
        assert needle.encode() not in raw, needle
    spans = {s.span_id.hex(): s for s in load(version, DOTNET_FIXTURES)}
    mine = [e for e in harness.declared(evts) if e["agent"]["id"] == f"dotnet-{version}"]
    kinds = [e["kind"] for e in mine]
    assert kinds.count("llm.request") == kinds.count("llm.response") == 9
    assert kinds.count("mcp.call") == kinds.count("mcp.result") == 4
    for e in mine:
        d = e["data"]
        span = spans[d["span_id"]]
        assert d["declared_agent_id"] == app.AGENT_ID
        assert d["otel_scope"]["name"] == "InvoiceApp"
        if e["kind"] == "llm.request":
            assert d["body_sha256"] == documented_hash(span, REQUEST_CONTENT)
        elif e["kind"] == "llm.response":
            assert d["body_sha256"] == documented_hash(span, RESPONSE_CONTENT)
        elif e["kind"] == "mcp.call":
            assert d["args_sha256"] == documented_hash(span, ("gen_ai.tool.call.arguments",))
            assert d["call_id"] == span.attrs["gen_ai.tool.call.id"]
        else:
            assert d["result_sha256"] == documented_hash(span, ("gen_ai.tool.call.result",))
            if d["tool"] == "charge_card":
                # Gap: the hash of "null", not result_missing.
                assert d["error"] == "System.InvalidOperationException"
                assert "result_missing" not in d


DOTNET_APP = os.environ.get("UNDENIA_DOTNET_APP", "")


@pytest.mark.gateway
@pytest.mark.skipif(
    not DOTNET_APP or shutil.which("dotnet") is None,
    reason="the .NET app is not built (set UNDENIA_DOTNET_APP to InvoiceAgent.dll)",
)
def test_live_dotnet_app_through_the_gateway(bins: Path, tmp_path: Path) -> None:
    key = "provider-key-TEST-" + os.urandom(4).hex()
    port = harness.free_port()
    provider = fake_provider.start(port, key)
    gw = harness.Gateway(bins, port, key)
    try:
        token = gw.token("dotnet-live")

        def run(service: str, bearer: str) -> int:
            env = {
                **{k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "OPENAI_"))},
                "APP_SERVICE": service,
                "OPENAI_BASE_URL": f"{gw.url}/openai/v1",
                "OPENAI_API_KEY": token,
                "UNDENIA_ENDPOINT": gw.url,
                "UNDENIA_TOKEN": bearer,
            }
            dotnet = shutil.which("dotnet") or "dotnet"
            out = subprocess.run(
                [dotnet, DOTNET_APP], env=env, capture_output=True, timeout=300, check=False
            )
            (tmp_path / f"{service}.log").write_bytes(out.stdout + out.stderr)
            return out.returncode

        with gw:
            assert run("dotnet-app", token) == 0
            # A refused token never breaks the app.
            assert run("dotnet-refused", "not-a-token") == 0
        export = gw.export()
        rust, py, output = gw.verify(export)
        assert rust and py, output
        raw = export.read_bytes()
        for value in (app.PROMPT, app.INSTRUCTIONS, fake_provider.ANSWER, "CANARY-", key, token):
            assert value.encode() not in raw
        evts = harness.events(export)
        mine = harness.declared(evts, "dotnet-app")
        kinds = [e["kind"] for e in mine]
        assert kinds.count("llm.request") == 9
        assert kinds.count("mcp.call") == 4
        assert {e["agent"]["id"] for e in mine} == {"dotnet-live"}
        assert {e["data"]["declared_agent_id"] for e in mine} == {app.AGENT_ID}
        assert not harness.declared(evts, "dotnet-refused")
        observed = [
            e for e in evts if e["kind"] == "llm.request" and e["data"].get("source") != "declared"
        ]
        assert len(observed) >= 9
    finally:
        provider.shutdown()
        gw.cleanup()
