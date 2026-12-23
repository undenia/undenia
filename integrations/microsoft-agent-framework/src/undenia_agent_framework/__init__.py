# SPDX-License-Identifier: Apache-2.0
"""Undenia helper for Microsoft Agent Framework.

Agent Framework already describes every model call and tool call with
OpenTelemetry GenAI spans; undenia-gateway's OTLP receiver turns them into
signed, chained evidence. This helper is optional: it sets the exporter up in
one call, turns Agent Framework's instrumentation on with the content the
gateway hashes, and names the agent on every model and tool span, which Agent
Framework only does on the ``invoke_agent`` span.

* :func:`instrument`: OTLP exporter to the gateway, with the token header,
  bounded queue and timeouts, on the global tracer provider
* :class:`AgentIdentityProcessor`: the span processor alone, for a tracer
  provider you configure yourself
* :func:`enable_agent_framework`: Agent Framework's switches alone
"""

from __future__ import annotations

from ._exporter import CountingExporter, ExportStats
from ._processor import AgentIdentityProcessor
from ._setup import Instrumentation, Stats, enable_agent_framework, instrument, traces_url
from ._version import __version__

__all__ = [
    "AgentIdentityProcessor",
    "CountingExporter",
    "ExportStats",
    "Instrumentation",
    "Stats",
    "__version__",
    "enable_agent_framework",
    "instrument",
    "traces_url",
]
