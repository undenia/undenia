#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * The OpenTelemetry path, without this package: the same application with the
 * AI SDK's own telemetry (`@ai-sdk/otel`, AI SDK 7) exporting its spans over
 * OTLP/HTTP to undenia-gateway's receiver (`POST /v1/otlp/traces`), which maps
 * the `ai.*` (LegacyOpenTelemetry) or GenAI (OpenTelemetry) attributes to
 * declared events.
 *
 * Usage: node e2e/otel-app.mjs <legacy|genai> <provider base URL> <api key>
 * with OTEL_EXPORTER_OTLP_TRACES_ENDPOINT and OTEL_EXPORTER_OTLP_TRACES_HEADERS set.
 */
import { LegacyOpenTelemetry, OpenTelemetry } from "@ai-sdk/otel";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-proto";
import { resourceFromAttributes } from "@opentelemetry/resources";
import { BasicTracerProvider, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";

import { runScenario } from "../test/support/app.mjs";

const [mode = "legacy", providerUrl, apiKey] = process.argv.slice(2);
const provider = new BasicTracerProvider({
  resource: resourceFromAttributes({ "service.name": `invoice-app-otel-${mode}`, "service.version": "1.0.0" }),
  spanProcessors: [new SimpleSpanProcessor(new OTLPTraceExporter({ timeoutMillis: 3000 }))],
});
const tracer = provider.getTracer("ai");
const integration = mode === "legacy" ? new LegacyOpenTelemetry({ tracer }) : new OpenTelemetry({ tracer });
const out = await runScenario({
  providerUrl,
  apiKey,
  scenario: "tool",
  extra: { telemetry: { functionId: "invoice-bot-otel", integrations: [integration] } },
});
console.log(JSON.stringify(out));
await provider.forceFlush();
await provider.shutdown();
process.exit(out.error ? 1 : 0);
