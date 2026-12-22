// SPDX-License-Identifier: Apache-2.0
/**
 * Undenia exporter for Mastra AI tracing (`@mastra/observability`).
 *
 * ```ts
 * import { Observability } from "@mastra/observability";
 * import { UndeniaExporter } from "@undenia/mastra";
 *
 * new Mastra({
 *   observability: new Observability({
 *     configs: { undenia: { serviceName: "my-app", exporters: [new UndeniaExporter()] } },
 *   }),
 * });
 * ```
 * @module
 */
export {
  apiHost,
  buildEvents,
  contentHash,
  type DeclaredEvent,
  DEFAULT_AGENT_ID,
  errorFields,
  LOCAL_SERVER,
  type MastraSpan,
  PROVIDER_SERVER,
  type SpanContext,
  SpanTypes,
  toJsonable,
  toolName,
} from "./mapping.js";
export {
  type AgentSource,
  type ClientFactory,
  type ConnectorStats,
  type MastraTracingEvent,
  mastraVersion,
  UndeniaExporter,
  type UndeniaExporterOptions,
} from "./exporter.js";
export const VERSION = "0.1.0";
