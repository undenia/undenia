# SPDX-License-Identifier: Apache-2.0
"""One call that sends Pydantic AI's spans to undenia-gateway."""

from __future__ import annotations

import ipaddress
import logging
import os
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from opentelemetry.exporter.otlp.proto.http import Compression
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ALWAYS_ON, ParentBased
from pydantic_ai import Agent
from pydantic_ai.models.instrumented import InstrumentationSettings

from ._exporter import CountingExporter, ExportStats
from ._processor import AgentNameProcessor
from ._version import __version__

TRACES_PATH = "/v1/otlp/traces"
DEFAULT_TIMEOUT = 5.0
DEFAULT_QUEUE_SIZE = 2048

log = logging.getLogger("undenia_pydantic_ai")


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
        processor: AgentNameProcessor,
        endpoint: str,
        owns_provider: bool,
    ) -> None:
        self.tracer_provider = tracer_provider
        self.endpoint = endpoint
        self._exporter = exporter
        self._processor = processor
        self._owns_provider = owns_provider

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
        """Flush and stop exporting. Called at interpreter exit as well."""
        try:
            if self._owns_provider:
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


def instrument(
    endpoint: str | None = None,
    token: str | None = None,
    *,
    service_name: str | None = None,
    service_version: str | None = None,
    tracer_provider: TracerProvider | None = None,
    include_content: bool = True,
    include_binary_content: bool = False,
    instrumentation_version: int | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_queue_size: int = DEFAULT_QUEUE_SIZE,
    ca_file: str | None = None,
    allow_insecure_http: bool = False,
    instrument_all_agents: bool = True,
) -> Instrumentation:
    """Send the spans of every Pydantic AI agent to undenia-gateway's OTLP receiver.

    ``endpoint`` is the gateway's base URL (or its full ``/v1/otlp/traces``
    URL), default ``UNDENIA_ENDPOINT``; ``token`` the gateway token, default
    ``UNDENIA_TOKEN``, sent as ``Authorization: Bearer``. ``service_name`` and
    ``service_version`` become the events' ``via`` (default
    ``OTEL_SERVICE_NAME``, else ``pydantic-ai``).

    With ``tracer_provider`` (for example the one ``logfire.configure()``
    set up), the helper adds its processors to it instead of creating one.
    Otherwise it creates a provider of its own (always-on sampling, not set
    as the global provider) and calls ``Agent.instrument_all()`` with it.

    ``include_content`` must stay on for the events to carry hashes of the
    messages, tool arguments and results (the gateway hashes them at
    reception). Binary content (images, files) is left out by default to keep
    the requests small. ``instrumentation_version`` is Pydantic AI's data
    format version (default: the installed release's default).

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

    owns_provider = tracer_provider is None
    if tracer_provider is None:
        attributes: dict[str, str] = {
            "service.name": service_name or os.environ.get("OTEL_SERVICE_NAME") or "pydantic-ai",
        }
        if service_version:
            attributes["service.version"] = service_version
        tracer_provider = TracerProvider(
            resource=Resource.create(attributes), sampler=ParentBased(ALWAYS_ON)
        )
    processor = AgentNameProcessor()
    tracer_provider.add_span_processor(processor)
    tracer_provider.add_span_processor(
        BatchSpanProcessor(
            exporter,
            max_queue_size=max_queue_size,
            max_export_batch_size=min(512, max_queue_size),
            export_timeout_millis=int(timeout * 1000) + 1000,
        )
    )
    if instrument_all_agents:
        settings: dict[str, Any] = {
            "tracer_provider": tracer_provider,
            "include_content": include_content,
            "include_binary_content": include_binary_content,
        }
        if instrumentation_version is not None:
            settings["version"] = instrumentation_version
        Agent.instrument_all(InstrumentationSettings(**settings))
    log.debug("undenia-pydantic-ai %s exporting to %s", __version__, url)
    return Instrumentation(tracer_provider, exporter, processor, url, owns_provider)
