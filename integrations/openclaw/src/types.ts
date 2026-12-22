// SPDX-License-Identifier: Apache-2.0
/**
 * The parts of OpenClaw's typed plugin hook payloads this connector reads.
 *
 * Declared structurally on purpose: the connector does not depend on
 * OpenClaw's (very large, fast-moving) type declarations, and every field is
 * read defensively, so a renamed or missing field degrades to "unknown"
 * instead of breaking the host. Field names were checked against OpenClaw
 * 2026.11.34 and 2026.12.17 (`dist/config-contracts-*.d.ts` and
 * `docs/plugins/hooks/*.md`), see design/0007-openclaw-connector.md.
 * @module
 */

/** Context passed to `llm_input` / `llm_output` handlers (`PluginHookAgentContext`). */
export interface AgentContext {
  runId?: string;
  agentId?: string;
  sessionId?: string;
  sessionKey?: string;
  modelProviderId?: string;
  modelId?: string;
  trigger?: string;
}

/** `llm_input`: the provider input of one model attempt. */
export interface LlmInputEvent {
  runId?: string;
  sessionId?: string;
  provider?: string;
  model?: string;
  systemPrompt?: string;
  prompt?: string;
  historyMessages?: unknown[];
  imagesCount?: number;
  tools?: unknown[];
}

/** `llm_output`: the provider output of one model attempt. */
export interface LlmOutputEvent {
  runId?: string;
  sessionId?: string;
  provider?: string;
  model?: string;
  resolvedRef?: string;
  harnessId?: string;
  assistantTexts?: string[];
  lastAssistant?: unknown;
  usage?: { input?: number; output?: number; cacheRead?: number; cacheWrite?: number; total?: number };
}

/** `model_call_ended`: metadata of one provider request (no content). */
export interface ModelCallEndedEvent {
  runId?: string;
  callId?: string;
  outcome?: string;
}

/** Context passed to `before_tool_call` / `after_tool_call` handlers (`PluginHookToolContext`). */
export interface ToolContext {
  agentId?: string;
  sessionId?: string;
  sessionKey?: string;
  runId?: string;
  toolName?: string;
  toolCallId?: string;
  toolKind?: string;
  trigger?: string;
}

/** `before_tool_call`. */
export interface BeforeToolCallEvent {
  toolName?: string;
  params?: unknown;
  toolKind?: string;
  toolInputKind?: string;
  runId?: string;
  toolCallId?: string;
}

/** `after_tool_call`. `result` and `error` are both optional: neither is proof of success. */
export interface AfterToolCallEvent {
  toolName?: string;
  params?: unknown;
  runId?: string;
  toolCallId?: string;
  result?: unknown;
  error?: string;
  durationMs?: number;
}

/** Result of a `before_tool_call` handler; `undefined` means "no decision". */
export interface BeforeToolCallResult {
  block?: boolean;
  blockReason?: string;
}

/** Hook names this connector registers. */
export type HookName = "llm_input" | "llm_output" | "model_call_ended" | "before_tool_call" | "after_tool_call" | "gateway_stop";

/** Options of `api.on`. */
export interface HookOptions {
  priority?: number;
  timeoutMs?: number;
}

/** The subset of `OpenClawPluginApi` the connector uses. */
export interface PluginApi {
  readonly id?: string;
  readonly version?: string;
  readonly pluginConfig?: unknown;
  readonly config?: unknown;
  readonly runtime?: { readonly version?: string } | undefined;
  readonly logger?: {
    info?: (message: string) => void;
    warn?: (message: string) => void;
    error?: (message: string) => void;
  };
  on(hook: HookName, handler: (event: never, ctx: never) => unknown, options?: HookOptions): void;
}
