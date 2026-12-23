# SPDX-License-Identifier: Apache-2.0
"""The two setups under test, and the traffic sent through them.

- ``otel``: agentgateway in front of the fake MCP server, A2A agent and
  provider, exporting its spans to undenia-gateway's OTLP receiver
  (``examples/otel/config.yaml``; ``otel-content`` swaps in
  ``config/undenia-tracing-content.yaml``).
- ``chain``: agentgateway in front of undenia-gateway, which proxies the fake
  MCP server and provider (``examples/chain/config.yaml``).

The example files are used as shipped, with three test-only changes: the
listener port, the provider address (the fake provider instead of
api.openai.com) and the loopback admin ports of :func:`harness.test_overlay`.
"""

from __future__ import annotations

import copy
import hashlib
import time
from dataclasses import dataclass, field
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import fakes
import harness

OTEL_TOKEN_AGENT = "agentgateway-prod"
CHAIN_MCP_AGENT = "agw-billing-mcp"
CHAIN_MODELS_AGENT = "agw-models"
DECLARED_AGENT = "billing-bot"
# The billing bot's API key value for agentgateway (a test value, not a secret).
BILLING_BOT_ID = "agw-test-id-billing-bot"
PROVIDER_KEY = "fake-provider-key-for-tests"
SETUPS = ("otel", "otel-content", "chain")
SPAN_FLUSH_SECS = 6.5

# Content sent by the client; none of it may reach the chain in clear.
CLIENT_MARKS = {
    "prompt": "client-prompt-text-3e5d",
    "tool_args": "INV-args-secret-77b1",
    "a2a_ask": "client-a2a-question-c0de",
}
TOOL_ARGS = {"invoice_id": CLIENT_MARKS["tool_args"]}


@dataclass
class Upstreams:
    """The fake provider, MCP server, A2A agent and OTLP backend."""

    openai: ThreadingHTTPServer
    openai_rec: fakes.Recorder
    mcp: ThreadingHTTPServer
    mcp_rec: fakes.Recorder
    a2a: ThreadingHTTPServer
    a2a_rec: fakes.Recorder
    otlp: ThreadingHTTPServer
    otlp_rec: fakes.Recorder

    def close(self) -> None:
        for s in (self.openai, self.mcp, self.a2a, self.otlp):
            s.shutdown()
            s.server_close()


def start_upstreams() -> Upstreams:
    openai, openai_rec = fakes.openai_server()
    mcp, mcp_rec = fakes.mcp_server()
    a2a, a2a_rec = fakes.a2a_server()
    otlp, otlp_rec = fakes.otlp_server()
    return Upstreams(openai, openai_rec, mcp, mcp_rec, a2a, a2a_rec, otlp, otlp_rec)


def _routes(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    routes = cfg["binds"][0]["listeners"][0]["routes"]
    if not isinstance(routes, list):
        raise TypeError("routes must be a list")
    return routes


def tracing_block(variant: str) -> dict[str, Any]:
    name = "undenia-tracing-content.yaml" if variant == "otel-content" else "undenia-tracing.yaml"
    block = harness.load_yaml(harness.CONFIG / name)["frontendPolicies"]["tracing"]
    if not isinstance(block, dict):
        raise TypeError("frontendPolicies.tracing must be a mapping")
    return block


def otel_config(variant: str, port: int, provider_port: int) -> dict[str, Any]:
    cfg = copy.deepcopy(harness.load_yaml(harness.EXAMPLES / "otel" / "config.yaml"))
    cfg["frontendPolicies"]["tracing"] = tracing_block(variant)
    cfg["binds"][0]["port"] = port
    for route in _routes(cfg):
        for backend in route.get("backends", []):
            if "ai" in backend:
                backend["ai"]["hostOverride"] = f"127.0.0.1:{provider_port}"
    return cfg


def chain_config(port: int) -> dict[str, Any]:
    cfg = copy.deepcopy(harness.load_yaml(harness.EXAMPLES / "chain" / "config.yaml"))
    cfg["binds"][0]["port"] = port
    return cfg


POLICY = """version: 1
default: allow
servers:
  billing:
    tools:
      refund_payment: deny
"""


@dataclass
class Setup:
    """One running setup: upstreams, undenia-gateway and agentgateway."""

    name: str
    agw_mode: str
    bin_dir: Path
    work: Path
    up: Upstreams = field(default_factory=start_upstreams)
    gateway: harness.Gateway | None = None
    agw: harness.Agentgateway | None = None
    agw_port: int = field(default_factory=harness.free_port)
    tokens: dict[str, str] = field(default_factory=dict)
    capture: bool = False  # send spans to the fake OTLP backend instead of the gateway
    env_overrides: dict[str, str] = field(default_factory=dict)  # failure tests

    def start(self) -> None:
        self.work.mkdir(parents=True, exist_ok=True)
        gw = harness.Gateway(
            self.bin_dir,
            self.work,
            self.up.openai.server_port,
            self.up.mcp.server_port,
            PROVIDER_KEY,
            policy=POLICY,
        )
        gw.setup()
        gw.start()
        self.gateway = gw
        if self.name == "chain":
            self.tokens = {
                "UNDENIA_TOKEN_MCP": gw.token(CHAIN_MCP_AGENT, "agentgateway billing MCP route"),
                "UNDENIA_TOKEN_MODELS": gw.token(CHAIN_MODELS_AGENT, "agentgateway model route"),
            }
            env = {
                "UNDENIA_GATEWAY_URL": gw.url,
                "UNDENIA_GATEWAY_HOST": f"127.0.0.1:{gw.port}",
                **self.tokens,
            }
            cfg = chain_config(self.agw_port)
        else:
            self.tokens = {"UNDENIA_TOKEN": gw.token(OTEL_TOKEN_AGENT, "agentgateway")}
            otlp_host = f"127.0.0.1:{gw.port}"
            if self.capture:
                otlp_host = f"127.0.0.1:{self.up.otlp.server_port}"
            env = {
                "UNDENIA_OTLP_HOST": otlp_host,
                "BILLING_MCP_URL": f"http://127.0.0.1:{self.up.mcp.server_port}/mcp",
                "PLANNER_A2A_HOST": f"127.0.0.1:{self.up.a2a.server_port}",
                "OPENAI_API_KEY": PROVIDER_KEY,
                "BILLING_BOT_KEY_SHA256": hashlib.sha256(BILLING_BOT_ID.encode()).hexdigest(),
                **self.tokens,
            }
            cfg = otel_config(self.name, self.agw_port, self.up.openai.server_port)
            if self.capture:
                cfg["frontendPolicies"]["tracing"]["path"] = "/v1/traces"
        env.update(self.env_overrides)
        self.agw = harness.Agentgateway(self.agw_mode, self.work, self.name, cfg, env)
        self.agw.start()

    def client(self) -> harness.Client:
        headers = {} if self.name == "chain" else {"authorization": f"Bearer {BILLING_BOT_ID}"}
        return harness.Client(f"http://127.0.0.1:{self.agw_port}", headers=headers)

    def stop(self) -> None:
        if self.agw is not None:
            if self.name != "chain" and self.agw.proc is not None:
                # agentgateway batches spans (OTEL_BSP_SCHEDULE_DELAY, 5 s) and its
                # shutdown flush can time out: wait for one scheduled export.
                time.sleep(SPAN_FLUSH_SECS)
            self.agw.stop()
        if self.gateway is not None:
            self.gateway.stop()

    def close(self) -> None:
        self.stop()
        self.up.close()


def run_traffic(client: harness.Client, *, a2a: bool) -> dict[str, Any]:
    """The calls of one run: model calls (plain, streamed, failed) and MCP calls.

    Returns what the client got back, for the checks.
    """
    out: dict[str, Any] = {}
    out["chat"] = client.chat("gpt-test", CLIENT_MARKS["prompt"])
    out["stream"] = client.chat("gpt-test", CLIENT_MARKS["prompt"], stream=True)
    out["failed"] = client.chat(fakes.FAILING_MODEL, CLIENT_MARKS["prompt"])
    client.mcp_initialize("/mcp")
    out["tools"] = client.mcp("/mcp", "tools/list")
    out["lookup"] = client.call_tool("/mcp", "lookup_invoice", TOOL_ARGS)
    out["charge"] = client.call_tool("/mcp", "charge_card", {"amount": 12})
    out["unknown"] = client.call_tool("/mcp", "nonexistent", {})
    out["refund"] = client.call_tool("/mcp", "refund_payment", {"amount": 5})
    if a2a:
        out["a2a"] = client.a2a_send("/a2a", CLIENT_MARKS["a2a_ask"], "ctx-e2e-1")
    return out
