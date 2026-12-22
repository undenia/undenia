# SPDX-License-Identifier: Apache-2.0
"""Undenia helper for Pydantic AI.

Pydantic AI already describes every model call and tool call with
OpenTelemetry GenAI spans; undenia-gateway's OTLP receiver turns them into
signed, chained evidence. This helper is optional: it sets the exporter up in
one call and names the agent on every span, which Pydantic AI 1.0 to 1.73
only does on the run span.

* :func:`instrument` — OTLP exporter to the gateway, with the token header,
  bounded queue and timeouts, and ``Agent.instrument_all()``
* :class:`AgentNameProcessor` — the span processor alone, for a tracer
  provider you configure yourself (Logfire, an existing OpenTelemetry setup)
"""

from __future__ import annotations

from ._exporter import CountingExporter, ExportStats
from ._processor import AgentNameProcessor
from ._setup import Instrumentation, Stats, instrument, traces_url
from ._version import __version__

__all__ = [
    "AgentNameProcessor",
    "CountingExporter",
    "ExportStats",
    "Instrumentation",
    "Stats",
    "__version__",
    "instrument",
    "traces_url",
]
