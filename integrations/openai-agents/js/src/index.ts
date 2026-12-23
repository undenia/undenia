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
 *
 * Strict mode (`strict: true` or `UNDENIA_OPENAI_AGENTS_STRICT=true`): wrap
 * each agent's model with `processor.wrapModel(model)`, or the run's model
 * provider with `processor.modelProvider(provider)`.
 * @module
 */
export {
  apiHost,
  buildEvents,
  contentHash,
  type DeclaredEvent,
  DEFAULT_AGENT_ID,
  guardrailApproval,
  llmRequestBefore,
  LOCAL_SERVER,
  type RequestedToolCall,
  requestedToolCalls,
  responseOnly,
  type SpanInfo,
  toJsonable,
  toolCallBefore,
} from "./mapping.js";
export { isStrictModel, REFUSAL_MESSAGE, StrictModelProvider, strictModel, UndeniaStrictModeError } from "./strict.js";
export {
  type AgentSource,
  agentsSdkVersion,
  type ClientFactory,
  type ConnectorStats,
  UndeniaTracingProcessor,
  type UndeniaTracingProcessorOptions,
} from "./processor.js";
export const VERSION = "0.1.0";
