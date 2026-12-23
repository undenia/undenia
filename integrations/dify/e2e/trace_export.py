# SPDX-License-Identifier: Apache-2.0
"""Traces sent by Dify's real OpenTelemetry trace provider to the gateway's OTLP receiver.

Run by ``e2e/run.py`` in a throw-away environment holding Dify's
``dify-trace-sdk`` and ``dify-trace-otel`` packages (from Dify's source at the
tested release). The provider is used as Dify's trace pipeline uses it:
``verify`` when the settings are saved, then ``send`` per trace unit, through
an egress that sends each request as is (Dify's egress adds its SSRF proxy).
The trace trees have the shapes Dify builds (``dify_trace_sdk.testing``):

1. a chat message: the ``message`` root and its ``llm`` span;
2. the agent's tool call, sent as its own unit under the message;
3. a workflow run: an LLM node and a tool node that fails;
4. failures: a token the gateway refuses (verification and export), and the
   gateway down; each must raise the provider's classified error, quickly.

Prints one JSON line per step (outcomes only). With ``--capture DIR``, also
writes each OTLP request decoded to JSON with every canary replaced by
``MARK`` (the test fixtures).

    python trace_export.py <otlp url> <down url> [--capture DIR]

Environment: UNDENIA_TOKEN (the app's gateway token), SERVICE_NAME, and the
canaries PROMPT, ANSWER, TOOL_ARGS, TOOL_RESULT, USER_ID, SESSION_ID.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from dify_trace_otel.config import OTelConfig  # type: ignore[import-not-found]
from dify_trace_otel.provider import OTelProvider  # type: ignore[import-not-found]
from dify_trace_sdk.egress import EgressResponse  # type: ignore[import-not-found]
from dify_trace_sdk.errors import (  # type: ignore[import-not-found]
    EgressError,
    TraceProviderError,
    VerificationError,
)
from dify_trace_sdk.model import (  # type: ignore[import-not-found]
    Span,
    SpanKind,
    SpanRef,
    SpanStatus,
    TokenUsage,
    Trace,
)
from google.protobuf.json_format import MessageToDict
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

URL, DOWN = sys.argv[1], sys.argv[2]
CAPTURE = Path(sys.argv[sys.argv.index("--capture") + 1]) if "--capture" in sys.argv else None
ENV = os.environ
CANARIES = [
    ENV[k] for k in ("PROMPT", "ANSWER", "TOOL_ARGS", "TOOL_RESULT", "USER_ID", "SESSION_ID")
]
CAPTURED: list[dict[str, object]] = []


def scrub(value: object) -> object:
    if isinstance(value, str):
        for canary in CANARIES:
            value = value.replace(canary, "MARK")
        return value
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


class Egress:
    """Dify's egress contract, without the SSRF proxy: one request, no retries."""

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        content: bytes | None,
        timeout: float,
        sensitive_url: bool,
    ) -> EgressResponse:
        if CAPTURE is not None and content:
            decoded = MessageToDict(ExportTraceServiceRequest.FromString(content))
            CAPTURED.append(
                {"content_type": headers.get("Content-Type"), "request": scrub(decoded)}
            )
        try:
            r = httpx.request(method, url, headers=dict(headers), content=content, timeout=timeout)
        except httpx.HTTPError as error:
            sent = not isinstance(error, httpx.ConnectError)
            raise EgressError("request failed", request_sent=sent) from None
        return EgressResponse(
            r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.content
        )

    def grpc_channel(self, endpoint: str) -> object:
        raise EgressError("gRPC is not used by the OpenTelemetry provider")


def ids(n: int) -> tuple[str, str]:
    return f"{n:032x}", f"{n:016x}"


T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def message_trace() -> Trace:
    trace_id, root = ids(0xD1F1)
    _, llm = ids(0xD1F2)
    return Trace(
        trace_id=trace_id,
        external_trace_id=None,
        session_id=ENV["SESSION_ID"],
        user_id=ENV["USER_ID"],
        parent=None,
        spans=(
            Span(
                span_id=root,
                parent_span_id=None,
                name="message",
                kind=SpanKind.CHAIN,
                start_time=T0,
                end_time=T0 + timedelta(seconds=2),
                status=SpanStatus.OK,
                inputs={"query": ENV["PROMPT"]},
                outputs=ENV["ANSWER"],
                attributes={"message_id": "m-e2e", "app_id": "app-e2e", "tenant_id": "ws-e2e"},
            ),
            Span(
                span_id=llm,
                parent_span_id=root,
                name="llm",
                kind=SpanKind.LLM,
                start_time=T0,
                end_time=T0 + timedelta(seconds=2),
                status=SpanStatus.OK,
                inputs=[{"role": "user", "content": ENV["PROMPT"]}],
                outputs=ENV["ANSWER"],
                model_name="gpt-e2e",
                model_provider="langgenius/openai_api_compatible/openai_api_compatible",
                usage=TokenUsage(prompt_tokens=50, completion_tokens=7, total_tokens=57),
                attributes={"message_id": "m-e2e"},
            ),
        ),
    )


def tool_fragment() -> Trace:
    trace_id, root = ids(0xD1F1)
    _, tool = ids(0xD1F3)
    return Trace(
        trace_id=trace_id,
        external_trace_id=None,
        session_id=ENV["SESSION_ID"],
        user_id=ENV["USER_ID"],
        parent=SpanRef(span_id=root, start_time=T0),
        spans=(
            Span(
                span_id=tool,
                parent_span_id=root,
                name="echo",
                kind=SpanKind.TOOL,
                start_time=T0 + timedelta(milliseconds=500),
                end_time=T0 + timedelta(seconds=1),
                status=SpanStatus.OK,
                inputs={"text": ENV["TOOL_ARGS"]},
                outputs=ENV["TOOL_RESULT"],
                attributes={
                    "message_id": "m-e2e",
                    "tool_info": {"provider_type": "mcp", "provider_id": "notes"},
                },
            ),
        ),
    )


def workflow_trace() -> Trace:
    trace_id, root = ids(0xD2F1)
    _, llm = ids(0xD2F2)
    _, tool = ids(0xD2F3)
    return Trace(
        trace_id=trace_id,
        external_trace_id=None,
        session_id="run-e2e",
        user_id=ENV["USER_ID"],
        parent=None,
        spans=(
            Span(
                span_id=root,
                parent_span_id=None,
                name="workflow",
                kind=SpanKind.CHAIN,
                start_time=T0,
                end_time=T0 + timedelta(seconds=5),
                status=SpanStatus.ERROR,
                error="Tool failed",
                inputs={"topic": ENV["PROMPT"]},
                outputs={},
                attributes={"workflow_run_id": "run-e2e", "app_id": "app-e2e"},
            ),
            Span(
                span_id=llm,
                parent_span_id=root,
                name="llm_Summarize",
                kind=SpanKind.LLM,
                start_time=T0 + timedelta(seconds=1),
                end_time=T0 + timedelta(seconds=3),
                status=SpanStatus.OK,
                inputs=[{"role": "user", "content": ENV["PROMPT"]}],
                outputs={"text": ENV["ANSWER"]},
                model_name="gpt-e2e",
                model_provider="langgenius/openai_api_compatible/openai_api_compatible",
                usage=TokenUsage(prompt_tokens=30, completion_tokens=10, total_tokens=40),
                attributes={"node_execution_id": "node-llm", "node_type": "llm"},
            ),
            Span(
                span_id=tool,
                parent_span_id=llm,
                name="tool_explode",
                kind=SpanKind.TOOL,
                start_time=T0 + timedelta(seconds=3),
                end_time=T0 + timedelta(seconds=5),
                status=SpanStatus.ERROR,
                error=f"failed on {ENV['TOOL_ARGS']}",
                inputs={"text": ENV["TOOL_ARGS"]},
                outputs={},
                attributes={"node_execution_id": "node-tool", "node_type": "tool"},
            ),
        ),
    )


def report(step: str, **fields: object) -> None:
    print(json.dumps({"step": step, **fields}), flush=True)


def config(url: str, token: str) -> OTelConfig:
    # Same fields as configure_dify.configure_trace.
    return OTelConfig(
        endpoint=url,
        headers=json.dumps({"Authorization": f"Bearer {token}"}),
        service_name=ENV["SERVICE_NAME"],
    )


def main() -> int:
    provider = OTelProvider(Egress())
    good = config(URL, ENV["UNDENIA_TOKEN"])
    provider.verify(good)
    report("verify", ok=True)
    for name, trace in (
        ("message", message_trace()),
        ("tool", tool_fragment()),
        ("workflow", workflow_trace()),
    ):
        provider.send(good, trace)
        report(name, ok=True, spans=len(trace.spans))
    if CAPTURE is not None:
        CAPTURE.mkdir(parents=True, exist_ok=True)
        (CAPTURE / "otlp-requests.json").write_text(json.dumps(CAPTURED, indent=1) + "\n")
    bad = config(URL, "ugw1.not-a-token")
    try:
        provider.verify(bad)
        report("verify-refused", ok=False)
    except VerificationError as error:
        report("verify-refused", ok=True, code=str(error))
    for step, cfg in (
        ("export-refused", bad),
        ("gateway-down", config(DOWN, ENV["UNDENIA_TOKEN"])),
    ):
        started = time.monotonic()
        try:
            provider.send(cfg, message_trace())
            report(step, ok=False)
        except TraceProviderError as error:
            report(
                step,
                ok=True,
                raised=type(error).__name__,
                seconds=round(time.monotonic() - started, 2),
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
