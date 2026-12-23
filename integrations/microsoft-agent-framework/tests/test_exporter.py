# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from collections.abc import Sequence

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from undenia_agent_framework import CountingExporter, ExportStats


class Fake(SpanExporter):
    def __init__(self, results: list[SpanExportResult | Exception]) -> None:
        self.results = results

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def shutdown(self) -> None:
        raise RuntimeError("shutdown")

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        raise RuntimeError("flush")


def test_counts_and_never_raises() -> None:
    spans: list[ReadableSpan] = [ReadableSpan(name="a"), ReadableSpan(name="b")]
    exporter = CountingExporter(
        Fake([SpanExportResult.SUCCESS, SpanExportResult.FAILURE, ValueError("down")])
    )
    assert exporter.export(spans) is SpanExportResult.SUCCESS
    assert exporter.export(spans[:1]) is SpanExportResult.FAILURE
    assert exporter.export(spans) is SpanExportResult.FAILURE
    exporter.shutdown()
    assert exporter.force_flush() is False
    assert exporter.stats() == ExportStats(
        exported_spans=2, failed_spans=3, failed_exports=2, errors=3
    )


class Ok(SpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None


def test_passes_flush_through() -> None:
    exporter = CountingExporter(Ok())
    assert exporter.force_flush() is True
    exporter.shutdown()
    assert exporter.stats().errors == 0
