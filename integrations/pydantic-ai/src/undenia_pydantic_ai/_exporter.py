# SPDX-License-Identifier: Apache-2.0
"""An OTLP span exporter wrapper that counts and never raises."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult


@dataclass(frozen=True)
class ExportStats:
    """What the exporter did since it started."""

    exported_spans: int
    failed_spans: int
    failed_exports: int
    errors: int


class CountingExporter(SpanExporter):
    """Wrap a span exporter: count exported and failed spans, swallow exceptions.

    The batch span processor already runs exports on its own thread and drops
    spans when its queue is full; this wrapper makes failures visible in
    :meth:`stats` instead of only in the logs.
    """

    def __init__(self, inner: SpanExporter) -> None:
        self._inner = inner
        self._lock = threading.Lock()
        self._exported = 0
        self._failed = 0
        self._failed_exports = 0
        self._errors = 0

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            result = self._inner.export(spans)
        except Exception:
            result = None
        with self._lock:
            if result is SpanExportResult.SUCCESS:
                self._exported += len(spans)
            else:
                self._failed += len(spans)
                self._failed_exports += 1
                if result is None:
                    self._errors += 1
        return result if result is not None else SpanExportResult.FAILURE

    def shutdown(self) -> None:
        try:
            self._inner.shutdown()
        except Exception:
            with self._lock:
                self._errors += 1

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        try:
            # Exporters without a buffer return None: nothing left to flush.
            return self._inner.force_flush(timeout_millis) is not False
        except Exception:
            with self._lock:
                self._errors += 1
            return False

    def stats(self) -> ExportStats:
        with self._lock:
            return ExportStats(self._exported, self._failed, self._failed_exports, self._errors)
