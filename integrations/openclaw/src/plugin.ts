// SPDX-License-Identifier: Apache-2.0
/**
 * Registers the connector's hooks on an OpenClaw plugin API.
 *
 * | OpenClaw hook       | Undenia event  |
 * | ------------------- | -------------- |
 * | `llm_input`         | `llm.request`  |
 * | `llm_output`        | `llm.response` |
 * | `before_tool_call`  | `mcp.call` (strict mode: blocks the call if it is not accepted in time) |
 * | `after_tool_call`   | `mcp.result`   |
 *
 * Every handler catches its own errors: a failure of the connector is counted
 * and reported to `onError`, never raised into OpenClaw. The only way the
 * connector changes what OpenClaw does is strict mode, which the operator
 * turns on explicitly.
 * @module
 */
import { uuid7 } from "@undenia/sdk/node";

import { type ConnectorConfig, parseConfig } from "./config.js";
import {
  type Agent,
  blockedResult,
  type DeclaredEvent,
  llmRequest,
  llmResponse,
  mcpServerNames,
  resolveAgent,
  toolCall,
  toolResult,
  type Via,
} from "./mapping.js";
import { Recorder, type RecorderOptions } from "./recorder.js";
import type {
  AfterToolCallEvent,
  AgentContext,
  BeforeToolCallEvent,
  BeforeToolCallResult,
  LlmInputEvent,
  LlmOutputEvent,
  ModelCallEndedEvent,
  PluginApi,
  ToolContext,
} from "./types.js";

/**
 * Priority of the `before_tool_call` handler: very low, so it runs after the
 * other plugins' gates (higher priorities run first; a block stops later
 * handlers). A call another plugin blocks is never declared, and in strict
 * mode the connector is the last gate before the call runs.
 */
export const TOOL_HOOK_PRIORITY = -10_000;
export const BLOCK_REASON = "Undenia strict mode: this tool call could not be recorded as evidence, so it was blocked.";
const MAX_TRACKED_RUNS = 4096;

/** What {@link registerConnector} returns, for tests and for the plugin entry. */
export interface ConnectorHandle {
  readonly config: ConnectorConfig | undefined;
  readonly recorder: Recorder | undefined;
  /** Flush and stop. Idempotent. */
  close(timeoutMs?: number): Promise<boolean>;
}

/** Extra options for tests. */
export interface ConnectorOptions extends Pick<RecorderOptions, "transport" | "flushIntervalMs" | "maxClients"> {
  env?: Readonly<Record<string, string | undefined>>;
  onError?: (message: string) => void;
  /** Install a `beforeExit` flush (default true). */
  flushOnExit?: boolean;
}

function warn(api: PluginApi, message: string): void {
  try {
    api.logger?.warn?.(`[undenia] ${message}`);
  } catch {
    // logging must never break the host
  }
}

function errorName(e: unknown): string {
  return e instanceof Error ? e.name : typeof e;
}

/** Bounded map of model attempts per run, to pair `llm.request` and `llm.response`. */
class Attempts {
  private readonly runs = new Map<string, number>();

  next(runId: string): number {
    const n = (this.runs.get(runId) ?? 0) + 1;
    this.runs.delete(runId);
    this.runs.set(runId, n);
    if (this.runs.size > MAX_TRACKED_RUNS) {
      const oldest = this.runs.keys().next().value as string;
      this.runs.delete(oldest);
    }
    return n;
  }

  current(runId: string): number {
    return this.runs.get(runId) ?? 1;
  }

  /** Remove and return the count of a run (0 if unknown). */
  take(runId: string): number {
    const n = this.runs.get(runId) ?? 0;
    this.runs.delete(runId);
    return n;
  }
}

/** Register the connector on `api`. Never throws. */
export function registerConnector(api: PluginApi, options: ConnectorOptions = {}): ConnectorHandle {
  const env = options.env ?? process.env;
  const parsed = parseConfig(api.pluginConfig, env);
  if (!parsed.success) {
    const issues = parsed.error.issues.map((i) => `${i.path.join(".") || "config"}: ${i.message}`).join("; ");
    warn(api, `invalid configuration, nothing is recorded: ${issues}`);
    return { config: undefined, recorder: undefined, close: () => Promise.resolve(true) };
  }
  const config = parsed.data;

  let recorder: Recorder;
  try {
    recorder = new Recorder({
      endpoint: config.endpoint,
      token: config.token,
      timeoutMs: config.timeoutMs,
      queueSize: config.queueSize,
      env,
      onError: (message) => {
        warn(api, message);
        try {
          options.onError?.(message);
        } catch {
          // never break the host
        }
      },
      ...(options.transport ? { transport: options.transport } : {}),
      ...(options.flushIntervalMs !== undefined ? { flushIntervalMs: options.flushIntervalMs } : {}),
      ...(options.maxClients !== undefined ? { maxClients: options.maxClients } : {}),
    });
  } catch (e) {
    warn(api, `cannot reach Undenia (${e instanceof Error ? e.message : errorName(e)}); nothing is recorded`);
    if (config.strict) {
      // Fail closed: strict mode promises that no tool runs unrecorded.
      api.on("before_tool_call", (): BeforeToolCallResult => ({ block: true, blockReason: BLOCK_REASON }), { priority: TOOL_HOOK_PRIORITY });
    }
    return { config, recorder: undefined, close: () => Promise.resolve(true) };
  }

  let openclawVersion: string | undefined;
  try {
    const v = api.runtime?.version;
    openclawVersion = typeof v === "string" && v ? v : undefined;
  } catch {
    openclawVersion = undefined;
  }
  const via: Via = openclawVersion ? { name: "openclaw", version: openclawVersion } : { name: "openclaw" };
  let mcpServers: ReadonlySet<string> = new Set();
  try {
    mcpServers = mcpServerNames(api.config);
  } catch {
    // unknown config shape: every tool is openclaw:local
  }
  const attempts = new Attempts();
  // Provider requests (model_call_ended) since the last llm_input of a run: one
  // model attempt can make several, for example around tool calls.
  const providerCalls = new Attempts();

  const agentFor = (ctx: { agentId?: unknown; sessionId?: unknown } | undefined, sessionId: unknown): Agent =>
    resolveAgent(ctx, sessionId, config.agentId);

  // Installed on the first event only: OpenClaw may register a plugin several
  // times (discovery, runtime) and only some registrations receive events.
  let exitHook = false;
  const watchExit = (): void => {
    if (exitHook || options.flushOnExit === false) return;
    exitHook = true;
    process.on("beforeExit", onBeforeExit);
  };

  const declare = (build: () => { agent: Agent; event: DeclaredEvent }, what: string): void => {
    watchExit();
    try {
      const { agent, event } = build();
      recorder.emit(agent, event.kind, event.data);
    } catch (e) {
      recorder.error(`${what} not recorded: ${errorName(e)}`);
    }
  };

  if (config.recordModelCalls) {
    api.on("llm_input", (event: LlmInputEvent, ctx: AgentContext) => {
      declare(() => {
        const runId = event.runId ?? ctx.runId;
        if (runId) providerCalls.take(runId);
        const requestId = runId ? `${runId}:${attempts.next(runId)}` : uuid7();
        return { agent: agentFor(ctx, event.sessionId), event: llmRequest(event, ctx, via, requestId) };
      }, "llm_input");
    });
    api.on("llm_output", (event: LlmOutputEvent, ctx: AgentContext) => {
      declare(() => {
        const runId = event.runId ?? ctx.runId;
        const requestId = runId ? `${runId}:${attempts.current(runId)}` : uuid7();
        const calls = runId ? providerCalls.take(runId) : 0;
        return { agent: agentFor(ctx, event.sessionId), event: llmResponse(event, ctx, via, requestId, calls) };
      }, "llm_output");
      // The end of a model attempt is a good moment to send: a one-shot
      // `openclaw agent exec` may exit soon after.
      recorder.kick();
    });
    api.on("model_call_ended", (event: ModelCallEndedEvent, ctx: AgentContext) => {
      try {
        const runId = event.runId ?? ctx.runId;
        if (typeof runId === "string" && runId) providerCalls.next(runId);
      } catch (e) {
        recorder.error(`model_call_ended not counted: ${errorName(e)}`);
      }
    });
  }

  if (config.recordToolCalls) {
    const callIdOf = (event: { toolCallId?: unknown }, ctx: ToolContext | undefined): string => {
      const id = event.toolCallId ?? ctx?.toolCallId;
      return typeof id === "string" && id ? id : uuid7();
    };
    api.on(
      "before_tool_call",
      (event: BeforeToolCallEvent, ctx: ToolContext): undefined | BeforeToolCallResult | Promise<undefined | BeforeToolCallResult> => {
        let agent: Agent;
        let callId: string;
        let call: DeclaredEvent;
        try {
          agent = agentFor(ctx, ctx.sessionId);
          callId = callIdOf(event, ctx);
          call = toolCall(event, ctx, via, mcpServers, callId);
        } catch (e) {
          recorder.error(`before_tool_call not recorded: ${errorName(e)}`);
          return config.strict ? { block: true, blockReason: BLOCK_REASON } : undefined;
        }
        watchExit();
        if (!config.strict) {
          recorder.emit(agent, call.kind, call.data);
          return undefined;
        }
        return recorder.sendNow(agent, call.kind, call.data, config.strictTimeoutMs).then((accepted) => {
          if (accepted) return undefined;
          declare(() => ({ agent, event: blockedResult(event, ctx, via, mcpServers, callId) }), "blocked call");
          return { block: true, blockReason: BLOCK_REASON };
        });
      },
      // In strict mode, give the handler a little more than its own timeout
      // (an operator can still lower it in `hooks.timeouts`; OpenClaw then
      // blocks the call itself, which keeps strict mode fail-closed).
      config.strict ? { priority: TOOL_HOOK_PRIORITY, timeoutMs: config.strictTimeoutMs + 1000 } : { priority: TOOL_HOOK_PRIORITY },
    );
    api.on("after_tool_call", (event: AfterToolCallEvent, ctx: ToolContext) => {
      declare(() => {
        const callId = callIdOf(event, ctx);
        return { agent: agentFor(ctx, ctx.sessionId), event: toolResult(event, ctx, via, mcpServers, callId) };
      }, "after_tool_call");
    });
  }

  let closed: Promise<boolean> | undefined;
  let flushing = false;
  function onBeforeExit(): void {
    // The event loop is empty: send what is still queued (the socket keeps the
    // process alive until it is done), once.
    if (flushing || !recorder.pending) return;
    flushing = true;
    void recorder.flush(3000).finally(() => {
      flushing = false;
    });
  }

  const close = (timeoutMs = 4000): Promise<boolean> => {
    closed ??= (async () => {
      process.removeListener("beforeExit", onBeforeExit);
      try {
        return await recorder.close(timeoutMs);
      } catch {
        return false;
      }
    })();
    return closed;
  };
  api.on("gateway_stop", () => close());
  try {
    const lifecycle = (api as { lifecycle?: { onDispose?: (cb: () => unknown) => unknown } }).lifecycle;
    lifecycle?.onDispose?.(() => close());
  } catch {
    // older hosts have no lifecycle API: gateway_stop and beforeExit still flush
  }

  try {
    const what = [config.recordModelCalls ? "model calls" : "", config.recordToolCalls ? "tool calls" : ""].filter(Boolean).join(" and ");
    api.logger?.info?.(`[undenia] recording ${what || "nothing"}${config.strict ? ` (strict mode, ${config.strictTimeoutMs} ms)` : ""}`);
  } catch {
    // logging must never break the host
  }
  return { config, recorder, close };
}
