// SPDX-License-Identifier: Apache-2.0
/**
 * Undenia tracing processor for the OpenAI Agents SDK (`@openai/agents`).
 *
 * ```ts
 * import { addTraceProcessor } from "@openai/agents";
 * import { UndeniaTracingProcessor } from "@undenia/openai-agents";
 *
 * addTraceProcessor(new UndeniaTracingProcessor());
 * ```
 * @module
 */
export {
  apiHost,
  buildEvents,
  contentHash,
  type DeclaredEvent,
  DEFAULT_AGENT_ID,
  guardrailApproval,
  LOCAL_SERVER,
  type SpanInfo,
  toJsonable,
} from "./mapping.js";
export {
  type AgentSource,
  agentsSdkVersion,
  type ClientFactory,
  type ConnectorStats,
  UndeniaTracingProcessor,
  type UndeniaTracingProcessorOptions,
} from "./processor.js";
export const VERSION = "0.1.0";
