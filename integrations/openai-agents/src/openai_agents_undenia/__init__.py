# SPDX-License-Identifier: Apache-2.0
"""Undenia tracing processor for the OpenAI Agents SDK.

Declares every generation, response, function tool call and MCP call of an
OpenAI Agents SDK run to the local Undenia sensor or to the Undenia gateway,
as ``llm.request`` / ``llm.response`` and ``mcp.call`` / ``mcp.result``
events. Handoffs and guardrails ride along as extra members, and a guardrail
whose tripwire fires is declared as ``approval.decided``. Only hashes of
prompts, responses, arguments and results leave the process.

* :class:`UndeniaTracingProcessor` — the tracing processor
* :meth:`UndeniaTracingProcessor.run_hooks` — run hooks for strict mode
  (calls declared before they run, refused with :class:`UndeniaStrictModeError`
  when Undenia cannot record them)
* :func:`install` — register it with ``agents.add_trace_processor``
* :func:`build_events` — the mapping, usable on recorded spans
"""

from __future__ import annotations

from typing import Any

from ._mapping import DeclaredEvent, SpanInfo, build_events, guardrail_approval
from ._processor import ConnectorStats, UndeniaTracingProcessor, processor_from_env
from ._strict import StrictRunHooks, UndeniaStrictModeError
from ._version import __version__

__all__ = [
    "ConnectorStats",
    "DeclaredEvent",
    "SpanInfo",
    "StrictRunHooks",
    "UndeniaStrictModeError",
    "UndeniaTracingProcessor",
    "__version__",
    "build_events",
    "guardrail_approval",
    "install",
    "processor_from_env",
]


def install(
    processor: UndeniaTracingProcessor | None = None, *, exclusive: bool = False, **options: Any
) -> UndeniaTracingProcessor:
    """Register the processor with the Agents SDK and return it.

    With ``exclusive=True`` it replaces the SDK's other processors, including
    the default exporter to the OpenAI traces dashboard (``set_trace_processors``);
    otherwise it is added next to them (``add_trace_processor``). Without a
    processor, one is built from ``options`` (or from the environment when
    there are none).
    """
    from agents import add_trace_processor, set_trace_processors  # noqa: PLC0415

    if processor is None:
        processor = UndeniaTracingProcessor(**options) if options else processor_from_env()
    if exclusive:
        set_trace_processors([processor])
    else:
        add_trace_processor(processor)
    return processor
