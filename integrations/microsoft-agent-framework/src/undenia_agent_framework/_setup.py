# SPDX-License-Identifier: Apache-2.0
"""One call that sends Microsoft Agent Framework's spans to undenia-gateway."""

from __future__ import annotations

import ipaddress
import logging
import os
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from agent_framework.observability import OBSERVABILITY_SETTINGS, enable_instrumentation
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http import Compression
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ALWAYS_ON, ParentBased

from ._exporter import CountingExporter, ExportStats
from ._processor import AgentIdentityProcessor
from ._version import __version__

TRACES_PATH = "/v1/otlp/traces"
DEFAULT_TIMEOUT = 5.0
DEFAULT_QUEUE_SIZE = 2048
# Agent Framework 1.15+ reads OTEL_SEMCONV_STABILITY_OPT_IN: without this token
# it falls back to the v1.36 baseline, where messages leave as log events and
# tool arguments and results are not emitted at all.
LATEST_CONVENTIONS = "gen_ai_latest_experimental"

log = logging.getLogger("undenia_agent_framework")


@dataclass(frozen=True)
class Stats:
    """Counters of one :class:`Instrumentation`."""

    exported_spans: int
    failed_spans: int
    failed_exports: int
    errors: int


class Instrumentation:
    """What :func:`instrument` set up. Every method is safe to call at any time."""

    def __init__(
        self,
        tracer_provider: TracerProvider,
        exporter: CountingExporter,
        processor: AgentIdentityProcessor,
        endpoint: str,
        owns_provider: bool,
    ) -> None:
        self.tracer_provider = tracer_provider
        self.endpoint = endpoint
        self.owns_provider = owns_provider
        self._exporter = exporter
        self._processor = processor

    def stats(self) -> Stats:
        """Spans exported and lost so far, and errors caught inside the helper."""
        e: ExportStats = self._exporter.stats()
        return Stats(
            e.exported_spans, e.failed_spans, e.failed_exports, e.errors + self._processor.errors
        )

    def force_flush(self, timeout_millis: int = 10_000) -> bool:
        """Export the spans still queued; ``False`` when that did not finish in time."""
        try:
            return bool(self.tracer_provider.force_flush(timeout_millis))
        except Exception:
            return False

    def shutdown(self) -> None:
        """Flush and stop exporting (the tracer provider also does it at exit)."""
        try:
            if self.owns_provider:
                self.tracer_provider.shutdown()
            else:
                self.tracer_provider.force_flush(10_000)
        except Exception:
            log.debug("shutdown failed", exc_info=False)


def traces_url(endpoint: str, *, allow_insecure_http: bool = False) -> str:
    """The OTLP traces URL of a gateway, from its base URL or the full URL.

    Refuses credentials or a query in the URL (they end up in proxy and
    server logs) and plain ``http`` to anything but a loopback address,
    unless ``allow_insecure_http`` (a private network, a TLS terminator in
    the same pod).
    """
    parts = urlsplit(endpoint.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("the Undenia endpoint must be an http(s) URL")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError(
            "the Undenia endpoint must not carry credentials, a query or a fragment; "
            "pass the token with `token=` or UNDENIA_TOKEN"
        )
    if parts.scheme == "http" and not allow_insecure_http and not _is_loopback(parts.hostname):
        raise ValueError(
            "refusing to send the gateway token over plain http to a non-loopback host; "
            "use https, or allow_insecure_http=True on a private network"
        )
    path = parts.path.rstrip("/")
    if not path.endswith(TRACES_PATH):
        path += TRACES_PATH
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _with_latest(opt_in: str | None) -> str | None:
    """``opt_in`` with the latest GenAI conventions token, or ``None`` if unset (the default)."""
    if opt_in is None:
        return None
    tokens = [t.strip() for t in opt_in.split(",") if t.strip()]
    if LATEST_CONVENTIONS in tokens:
        return opt_in
    return ",".join([*tokens, LATEST_CONVENTIONS])


def enable_agent_framework(*, sensitive_data: bool = True, latest_conventions: bool = True) -> None:
    """Turn Agent Framework's own instrumentation on, as the gateway needs it.

    ``sensitive_data`` (Agent Framework's ``enable_sensitive_data``, off by
    default in every release) puts messages, tool arguments and results on
    the spans, for the gateway to hash. ``latest_conventions`` makes Agent
    Framework 1.15+ keep the latest GenAI conventions even when
    ``OTEL_SEMCONV_STABILITY_OPT_IN`` is set for other instrumentations without
    ``gen_ai_latest_experimental`` (Agent Framework's own setting only; the
    environment is not changed). Agent Framework 1.0 to 1.5 has instrumentation
    off by default; this turns it on.
    """
    enable_instrumentation(enable_sensitive_data=sensitive_data)
    if latest_conventions and hasattr(OBSERVABILITY_SETTINGS, "otel_semconv_stability_opt_in"):
        current = OBSERVABILITY_SETTINGS.otel_semconv_stability_opt_in
        updated = _with_latest(current)
        if updated != current:
            log.info("Agent Framework: keeping the latest GenAI conventions (%s)", updated)
            OBSERVABILITY_SETTINGS.otel_semconv_stability_opt_in = updated


def instrument(
    endpoint: str | None = None,
    token: str | None = None,
    *,
    service_name: str | None = None,
    service_version: str | None = None,
    tracer_provider: TracerProvider | None = None,
    sensitive_data: bool = True,
    latest_conventions: bool = True,
    timeout: float = DEFAULT_TIMEOUT,
    max_queue_size: int = DEFAULT_QUEUE_SIZE,
    ca_file: str | None = None,
    allow_insecure_http: bool = False,
) -> Instrumentation:
    """Send the spans of every Agent Framework agent to undenia-gateway's OTLP receiver.

    ``endpoint`` is the gateway's base URL (or its full ``/v1/otlp/traces``
    URL), default ``UNDENIA_ENDPOINT``; ``token`` the gateway token, default
    ``UNDENIA_TOKEN``, sent as ``Authorization: Bearer``. ``service_name`` and
    ``service_version`` become the events' ``via`` (default
    ``OTEL_SERVICE_NAME``, else ``agent-framework``).

    Agent Framework writes its spans to the *global* tracer provider. With
    ``tracer_provider``, or when the global provider already is an
    OpenTelemetry SDK provider (set by ``configure_otel_providers()``,
    ``configure_azure_monitor()`` or your own setup), the helper adds its
    processors to it and your other exporters keep working. Otherwise it
    creates a provider (always-on sampling) and sets it as the global one.

    Then it turns Agent Framework's instrumentation on with sensitive data
    (see :func:`enable_agent_framework`): ``sensitive_data`` must stay on
    for the events to carry hashes of the messages, tool arguments and
    results (the gateway hashes them at reception and drops the text).

    Spans are exported in batches from a background thread, with a bounded
    queue (``max_queue_size``, newest spans dropped when full) and a bounded
    ``timeout`` per export: the agent is never held by the gateway.
    Configuration errors raise :class:`ValueError` here, at startup; nothing
    raises afterwards.
    """
    endpoint = endpoint or os.environ.get("UNDENIA_ENDPOINT")
    if not endpoint:
        raise ValueError("no Undenia endpoint: pass endpoint= or set UNDENIA_ENDPOINT")
    url = traces_url(endpoint, allow_insecure_http=allow_insecure_http)
    token = token if token is not None else os.environ.get("UNDENIA_TOKEN")
    if not token:
        raise ValueError("no gateway token: pass token= or set UNDENIA_TOKEN")
    if any(c in token for c in "\r\n"):
        raise ValueError("the gateway token must be a single line")
    if timeout <= 0 or max_queue_size <= 0:
        raise ValueError("timeout and max_queue_size must be positive")

    exporter_args: dict[str, Any] = {
        "endpoint": url,
        "headers": {"authorization": f"Bearer {token}"},
        "timeout": timeout,
        "compression": Compression.Gzip,
    }
    ca_file = ca_file or os.environ.get("UNDENIA_CA_FILE")
    if ca_file:
        exporter_args["certificate_file"] = ca_file
    cert, key = os.environ.get("UNDENIA_CLIENT_CERT"), os.environ.get("UNDENIA_CLIENT_KEY")
    if cert and key:
        exporter_args["client_certificate_file"] = cert
        exporter_args["client_key_file"] = key
    exporter = CountingExporter(OTLPSpanExporter(**exporter_args))

    owns_provider = False
    if tracer_provider is None:
        current = trace.get_tracer_provider()
        if isinstance(current, TracerProvider):
            tracer_provider = current
        else:
            attributes: dict[str, str] = {
                "service.name": service_name
                or os.environ.get("OTEL_SERVICE_NAME")
                or "agent-framework",
            }
            if service_version:
                attributes["service.version"] = service_version
            tracer_provider = TracerProvider(
                resource=Resource.create(attributes), sampler=ParentBased(ALWAYS_ON)
            )
            trace.set_tracer_provider(tracer_provider)
            owns_provider = True
    processor = AgentIdentityProcessor()
    tracer_provider.add_span_processor(processor)
    tracer_provider.add_span_processor(
        BatchSpanProcessor(
            exporter,
            max_queue_size=max_queue_size,
            max_export_batch_size=min(512, max_queue_size),
            export_timeout_millis=int(timeout * 1000) + 1000,
        )
    )
    enable_agent_framework(sensitive_data=sensitive_data, latest_conventions=latest_conventions)
    log.debug("undenia-agent-framework %s exporting to %s", __version__, url)
    return Instrumentation(tracer_provider, exporter, processor, url, owns_provider)
