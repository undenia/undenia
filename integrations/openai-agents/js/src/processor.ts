// SPDX-License-Identifier: Apache-2.0
/**
 * The OpenAI Agents SDK tracing processor that declares every call to Undenia.
 * @module
 */
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";

import { getCurrentSpan, getCurrentTrace } from "@openai/agents-core";
import type { Model, ModelProvider, ModelRequest, Trace, TracingProcessor } from "@openai/agents-core";
import { type Client, type ClientStats, DEFAULT_SEND_NOW_TIMEOUT_MS, uuid7 } from "@undenia/sdk";
import { createClient } from "@undenia/sdk/node";

import {
  buildEvents,
  contentHash,
  cut,
  type DeclaredEvent,
  DEFAULT_AGENT_ID,
  guardrailApproval,
  llmRequestBefore,
  MAX_AGENT_ID_BYTES,
  MAX_AGENT_NAME_BYTES,
  MAX_LABEL_BYTES,
  requestedToolCalls,
  responseOnly,
  type SpanInfo,
  toolCallBefore,
} from "./mapping.js";
import { Pending, REFUSAL_MESSAGE, type StrictGate, StrictModelProvider, strictModel, UndeniaStrictModeError } from "./strict.js";

type AnySpan = Parameters<TracingProcessor["onSpanEnd"]>[0];

/** Where the agent id comes from, in order: the enclosing agent span, the workflow name. */
export type AgentSource = "agent" | "workflow";

export type ClientFactory = (agentId: string, agentName: string) => Client;

/** Options of {@link UndeniaTracingProcessor}. */
export interface UndeniaTracingProcessorOptions {
  /** `unix://…`, `pipe://…` or `https://…`; defaults to `UNDENIA_ENDPOINT`, then the local sensor. */
  endpoint?: string;
  /** Gateway bearer token; defaults to `UNDENIA_TOKEN`. */
  token?: string;
  agentFrom?: readonly AgentSource[];
  /** Agent id when no source matches (default `openai-agents`). */
  defaultAgentId?: string;
  /** Declare a guardrail whose tripwire fires as `approval.decided` (default true). */
  guardrailApprovals?: boolean;
  /** Clients kept in memory, one per agent (default 256). */
  maxClients?: number;
  /** Version of the Agents SDK written in `via.version` (default: read from `@openai/agents-core`). */
  sdkVersion?: string;
  clientFactory?: ClientFactory;
  /** Called with a short message on each internal error. */
  onError?: (message: string) => void;
  /**
   * Strict mode: models wrapped by {@link UndeniaTracingProcessor.wrapModel} or
   * {@link UndeniaTracingProcessor.modelProvider} declare each model call and
   * each tool call before it runs, and refuse it with
   * {@link UndeniaStrictModeError} when Undenia does not accept the
   * declaration. Defaults to `UNDENIA_OPENAI_AGENTS_STRICT` (`true`, `1`,
   * `yes`, `on`), else false.
   */
  strict?: boolean;
  /**
   * Strict mode: how long to wait for Undenia, in milliseconds (at most
   * 60,000). Defaults to `UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT` (seconds),
   * else 2,000.
   */
  strictTimeoutMs?: number;
  /** Environment read for the strict-mode defaults (default `process.env`). */
  env?: Record<string, string | undefined>;
  /** Passed to each SDK client (queue size, timeouts…). */
  clientOptions?: { queueSize?: number; batchSize?: number; flushIntervalMs?: number; maxRetries?: number; timeoutMs?: number };
}

/** Counters of a processor, plus the sum of its clients' counters. */
export interface ConnectorStats {
  spansRecorded: number;
  spansIgnored: number;
  guardrailsDenied: number;
  /** Strict mode: calls declared before they ran. */
  strictDeclared: number;
  /** Strict mode: calls refused because Undenia did not accept their declaration. */
  strictRefused: number;
  /** Strict mode: finished calls with no declaration to link to (a model not wrapped, or a link not found). */
  strictUnmatched: number;
  errors: number;
  clients: number;
  queued: number;
  sent: number;
  droppedQueueFull: number;
  droppedAfterRetries: number;
  rejected: number;
  lastError: string | null;
}

interface SpanNode {
  parentId: string | null;
  agent: string | undefined;
}

interface TraceState {
  workflow: string | undefined;
  pending: Record<string, unknown>;
}

const MAX_SPANS = 100_000;
const MAX_TRACES = 10_000;
const AGENT_SOURCES: ReadonlySet<string> = new Set(["agent", "workflow"]);
const MAX_TOOL_SERVERS = 4096;
const MAX_STRICT_TIMEOUT_MS = 60_000;
const LLM_SPANS: ReadonlySet<unknown> = new Set(["generation", "response"]);
const TRUE = new Set(["1", "true", "yes", "on"]);

function strictTimeoutFromEnv(value: string | undefined): number | undefined {
  if (value === undefined || !value.trim()) return undefined;
  const seconds = Number(value);
  if (!Number.isFinite(seconds)) throw new RangeError("UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT must be a number of seconds");
  return seconds * 1000;
}

/** Version of the installed `@openai/agents-core`, or undefined when it cannot be read. */
export function agentsSdkVersion(): string | undefined {
  try {
    const require = createRequire(import.meta.url);
    let dir = dirname(require.resolve("@openai/agents-core"));
    for (let i = 0; i < 6; i++) {
      try {
        const pkg = JSON.parse(readFileSync(join(dir, "package.json"), "utf8")) as { name?: unknown; version?: unknown };
        if (pkg.name === "@openai/agents-core" && typeof pkg.version === "string") return pkg.version;
      } catch {
        // no package.json at this level
      }
      dir = dirname(dir);
    }
  } catch {
    // not resolvable from here
  }
  return undefined;
}

function errorName(e: unknown): string {
  return e instanceof Error ? e.name : typeof e;
}

/**
 * Tracing processor that declares generations, tool calls and MCP calls to Undenia.
 *
 * ```ts
 * import { addTraceProcessor } from "@openai/agents";
 * import { UndeniaTracingProcessor } from "@undenia/openai-agents";
 *
 * addTraceProcessor(new UndeniaTracingProcessor());
 * ```
 *
 * Only hashes of prompts, responses, tool arguments and results leave the
 * process. A failure inside the processor never reaches the agent.
 */
export class UndeniaTracingProcessor implements TracingProcessor, StrictGate {
  private readonly options: UndeniaTracingProcessorOptions;
  private readonly agentFrom: readonly AgentSource[];
  private readonly defaultAgentId: string;
  private readonly maxClients: number;
  private readonly factory: ClientFactory;
  private readonly sdkVersion: string | null;
  private readonly clients = new Map<string, Client>();
  private readonly spans = new Map<string, SpanNode>();
  private readonly traces = new Map<string, TraceState>();
  private readonly retired: ClientStats = { queued: 0, sent: 0, droppedQueueFull: 0, droppedAfterRetries: 0, rejected: 0, lastError: null };
  private readonly retiring = new Set<Promise<unknown>>();
  private readonly counters = {
    spansRecorded: 0,
    spansIgnored: 0,
    guardrailsDenied: 0,
    strictDeclared: 0,
    strictRefused: 0,
    strictUnmatched: 0,
    errors: 0,
    lastError: null as string | null,
  };
  private readonly strictMode: boolean;
  private readonly strictTimeoutMs: number;
  // Calls declared before they ran: model calls by (trace, parent span), tool
  // calls by the model's call id, then by (trace, name, arguments), (trace, name).
  private readonly pendingLlm = new Pending();
  private readonly pendingTools = new Pending();
  // MCP tool name -> server label, learned from listing and call spans.
  private readonly toolServers = new Map<string, string>();
  private warnedUnmatched = false;

  constructor(options: UndeniaTracingProcessorOptions = {}) {
    const agentFrom = options.agentFrom ?? ["agent", "workflow"];
    const unknown = agentFrom.filter((s) => !AGENT_SOURCES.has(s));
    if (unknown.length) throw new RangeError(`unknown agent sources: ${unknown.join(", ")}`);
    const defaultAgentId = options.defaultAgentId ?? DEFAULT_AGENT_ID;
    if (!defaultAgentId) throw new RangeError("defaultAgentId must not be empty");
    const maxClients = options.maxClients ?? 256;
    if (maxClients < 1 || maxClients > 100_000) throw new RangeError("maxClients out of range");
    this.options = options;
    this.agentFrom = agentFrom;
    this.defaultAgentId = defaultAgentId;
    this.maxClients = maxClients;
    this.factory = options.clientFactory ?? ((id, name) => this.defaultFactory(id, name));
    this.sdkVersion = options.sdkVersion ?? agentsSdkVersion() ?? null;
    const env = options.env ?? process.env;
    this.strictMode = options.strict ?? TRUE.has((env.UNDENIA_OPENAI_AGENTS_STRICT ?? "").trim().toLowerCase());
    const timeout = options.strictTimeoutMs ?? strictTimeoutFromEnv(env.UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT) ?? DEFAULT_SEND_NOW_TIMEOUT_MS;
    if (!(timeout > 0 && timeout <= MAX_STRICT_TIMEOUT_MS)) throw new RangeError("strictTimeoutMs out of range");
    this.strictTimeoutMs = timeout;
  }

  // -- TracingProcessor ---------------------------------------------------------

  onTraceStart(trace: Trace): Promise<void> {
    this.guard(() => {
      this.traces.set(trace.traceId, { workflow: typeof trace.name === "string" ? trace.name : undefined, pending: {} });
      while (this.traces.size > MAX_TRACES) this.traces.delete(this.traces.keys().next().value!);
    });
    return Promise.resolve();
  }

  onTraceEnd(trace: Trace): Promise<void> {
    this.guard(() => this.traces.delete(trace.traceId));
    return Promise.resolve();
  }

  onSpanStart(span: AnySpan): Promise<void> {
    // Only the parent link and the agent name are kept.
    this.guard(() => {
      const data = span.spanData as { type?: unknown; name?: unknown };
      const agent = data.type === "agent" && typeof data.name === "string" && data.name ? data.name : undefined;
      this.spans.set(span.spanId, { parentId: span.parentId, agent });
      while (this.spans.size > MAX_SPANS) this.spans.delete(this.spans.keys().next().value!);
    });
    return Promise.resolve();
  }

  onSpanEnd(span: AnySpan): Promise<void> {
    this.guard(() => {
      this.record(span);
    });
    return Promise.resolve();
  }

  async shutdown(timeout?: number): Promise<void> {
    await this.close(timeout ?? 5000);
  }

  async forceFlush(): Promise<void> {
    await this.flush();
  }

  // -- public helpers ---------------------------------------------------------------

  get stats(): ConnectorStats {
    const out: ConnectorStats = {
      ...this.counters,
      clients: this.clients.size,
      queued: 0,
      sent: 0,
      droppedQueueFull: 0,
      droppedAfterRetries: 0,
      rejected: 0,
    };
    for (const s of [this.retired, ...[...this.clients.values()].map((c) => c.stats)]) {
      out.queued += s.queued;
      out.sent += s.sent;
      out.droppedQueueFull += s.droppedQueueFull;
      out.droppedAfterRetries += s.droppedAfterRetries;
      out.rejected += s.rejected;
      out.lastError = s.lastError ?? out.lastError;
    }
    return out;
  }

  /** Wait until every client has sent its queue. Resolves false on timeout. */
  async flush(timeoutMs = 5000): Promise<boolean> {
    const results = await Promise.all([...this.clients.values()].map((c) => c.flush(timeoutMs)));
    return results.every(Boolean);
  }

  /** Flush and close every client. The processor can still be used afterwards. */
  async close(timeoutMs = 5000): Promise<boolean> {
    const clients = [...this.clients.values()];
    this.clients.clear();
    const results = await Promise.all(clients.map((c) => c.close(timeoutMs)));
    await Promise.all([...this.retiring]);
    for (const c of clients) this.absorb(c.stats);
    return results.every(Boolean);
  }

  // -- strict mode --------------------------------------------------------------------

  /** Whether wrapped models gate calls on Undenia. */
  get strict(): boolean {
    return this.strictMode;
  }

  /**
   * Wrap a `Model` for strict mode: pass it as an agent's `model`, or as the
   * run's `model`. When the processor is not strict, the wrapper only passes
   * calls on, so an application can always wrap and switch strict mode with
   * the environment. `modelName` names the model in declarations when the
   * model object does not expose it (the Chat Completions model keeps it
   * private).
   */
  wrapModel(model: Model, modelName?: string): Model {
    return strictModel(this, model, modelName);
  }

  /**
   * Wrap a `ModelProvider` for strict mode, for agents whose model is a name:
   * `new Runner({ modelProvider: processor.modelProvider(new OpenAIProvider()) })`.
   * Agents whose model is a `Model` object need {@link wrapModel}.
   */
  modelProvider(inner: ModelProvider): ModelProvider {
    return new StrictModelProvider(this, inner);
  }

  /** @internal Declare a model request before it is sent (called by the strict model). */
  async gateRequest(model: Model, request: ModelRequest, modelName?: string): Promise<void> {
    const where = this.here();
    const token = uuid7();
    const event = llmRequestBefore(token, model, request.systemInstructions, request.input, { ...where.info, modelName: modelName ?? null });
    await this.declare([event], where.agent);
    if (where.info.traceId) this.pendingLlm.push([`l|${where.info.traceId}|${where.info.parentId ?? ""}`], token);
  }

  /** @internal Declare the tool calls of a model output before the runner sees them. */
  async gateTools(request: ModelRequest, output: readonly unknown[]): Promise<void> {
    const calls = requestedToolCalls(output, request.tools, request.handoffs);
    if (!calls.length) return;
    const where = this.here();
    const traceId = where.info.traceId ?? "";
    const tokens: string[] = [];
    const events = calls.map((call) => {
      const token = uuid7();
      tokens.push(token);
      const event = toolCallBefore(token, call.tool, this.toolServers.get(call.tool), call.args, where.info);
      const keys = [`n|${traceId}|${event.data.tool as string}`];
      keys.unshift(`a|${traceId}|${event.data.tool as string}|${event.data.args_sha256 as string}`);
      if (call.callId) keys.unshift(`c|${call.callId}`);
      if (traceId || call.callId) this.pendingTools.push(keys, token);
      return event;
    });
    try {
      await this.declare(events, where.agent);
    } catch (e) {
      for (const token of tokens) this.pendingTools.discard(token);
      throw e;
    }
  }

  /** Links a function span to the model's call id (SDKs that report it, before the tool runs). */
  onFunctionToolCallId(span: { spanId: string }, callId: string): void {
    this.guard(() => {
      const token = this.pendingTools.pop([`c|${callId}`]);
      if (token !== undefined) this.pendingTools.push([`s|${span.spanId}`], token);
    });
  }

  /** The trace, parent span, workflow and agent of the model call running now. */
  private here(): { info: { traceId?: string; parentId?: string; workflow?: string; sdkVersion: string | null }; agent: string } {
    const trace = getCurrentTrace();
    const span = getCurrentSpan();
    const workflow = trace && typeof trace.name === "string" && trace.name ? trace.name : undefined;
    const info: { traceId?: string; parentId?: string; workflow?: string; sdkVersion: string | null } = { sdkVersion: this.sdkVersion };
    if (trace) info.traceId = trace.traceId;
    if (span) info.parentId = span.spanId;
    if (workflow) info.workflow = workflow;
    let agent: string | undefined;
    if (span && this.agentFrom[0] === "agent") {
      const data = span.spanData as { type?: unknown; name?: unknown; agent_name?: unknown };
      const own = data.type === "agent" ? data.name : data.type === "turn" ? data.agent_name : undefined;
      if (typeof own === "string" && own) agent = own;
    }
    agent ??= this.agentOf(span ? span.spanId : null, workflow);
    return { info, agent: cut(agent, MAX_AGENT_NAME_BYTES) };
  }

  /** Send `events` now; reject with {@link UndeniaStrictModeError} unless Undenia took them all. */
  private async declare(events: DeclaredEvent[], agent: string): Promise<void> {
    let accepted = true;
    try {
      const client = this.client(cut(agent, MAX_AGENT_ID_BYTES), agent);
      const dropped = this.droppedSoFar();
      const results = await Promise.allSettled(
        events.map((event) => {
          if (dropped) event.data.connector_dropped = dropped;
          return client.sendNow(event.kind, event.data, { timeoutMs: this.strictTimeoutMs });
        }),
      );
      for (const r of results) {
        if (r.status === "rejected") {
          accepted = false;
          this.error(`@undenia/openai-agents: strict: ${errorName(r.reason)}`);
        }
      }
    } catch (e) {
      accepted = false;
      this.error(`@undenia/openai-agents: strict: ${errorName(e)}`);
    }
    if (accepted) {
      this.counters.strictDeclared += events.length;
      return;
    }
    this.counters.strictRefused += events.length;
    this.error(`@undenia/openai-agents: ${REFUSAL_MESSAGE}`);
    throw new UndeniaStrictModeError();
  }

  private droppedSoFar(): number {
    const stats = this.stats;
    return stats.droppedQueueFull + stats.droppedAfterRetries + stats.rejected;
  }

  /** The declared request of a finished call span, if strict mode declared one. */
  private predeclared(type: unknown, info: SpanInfo, data: Record<string, unknown>): string | undefined {
    if (!this.strictMode) return undefined;
    let token: string | undefined;
    if (LLM_SPANS.has(type)) {
      token = this.pendingLlm.pop([`l|${info.traceId}|${info.parentId ?? ""}`]);
    } else if (type === "function") {
      const name = cut(typeof data.name === "string" && data.name.trim() ? data.name.trim() : "unknown", MAX_LABEL_BYTES);
      const keys = [`s|${info.spanId}`, `n|${info.traceId}|${name}`];
      if (typeof data.input === "string" && data.input) keys.splice(1, 0, `a|${info.traceId}|${name}|${contentHash(data.input)}`);
      token = this.pendingTools.pop(keys);
    } else {
      return undefined;
    }
    if (token === undefined) {
      this.counters.strictUnmatched++;
      if (!this.warnedUnmatched) {
        this.warnedUnmatched = true;
        try {
          this.options.onError?.("@undenia/openai-agents: strict: a call ran without a strict-mode declaration (is its model wrapped?)");
        } catch {
          // a broken callback must not break the agent
        }
      }
    }
    return token;
  }

  private learnServers(type: unknown, data: Record<string, unknown>): void {
    const remember = (tool: unknown, server: unknown): void => {
      if (typeof tool !== "string" || !tool || typeof server !== "string" || !server) return;
      this.toolServers.delete(tool);
      this.toolServers.set(tool, cut(server, MAX_LABEL_BYTES));
      while (this.toolServers.size > MAX_TOOL_SERVERS) this.toolServers.delete(this.toolServers.keys().next().value!);
    };
    if (type === "mcp_tools" && Array.isArray(data.result)) {
      for (const tool of data.result.slice(0, 1024)) remember(tool, data.server);
    } else if (type === "function" && data.mcp_data !== undefined) {
      const mcp = data.mcp_data;
      let server: unknown = typeof mcp === "object" && mcp !== null ? (mcp as Record<string, unknown>).server : mcp;
      if (typeof server === "string") {
        try {
          const parsed = JSON.parse(server) as unknown;
          if (typeof parsed === "object" && parsed !== null) server = (parsed as Record<string, unknown>).server;
        } catch {
          // a plain label
        }
      }
      remember(data.name, server);
    }
  }

  // -- internals ----------------------------------------------------------------------

  private defaultFactory(agentId: string, agentName: string): Client {
    const o = this.options;
    const extra = o.clientOptions ?? {};
    return createClient({
      agentId,
      agentName,
      ...(o.endpoint !== undefined ? { endpoint: o.endpoint } : {}),
      ...(o.token !== undefined ? { token: o.token } : {}),
      ...(o.onError !== undefined ? { onError: o.onError } : {}),
      ...extra,
    });
  }

  private absorb(s: ClientStats): void {
    const r = this.retired;
    r.queued += s.queued;
    r.sent += s.sent;
    r.droppedQueueFull += s.droppedQueueFull;
    r.droppedAfterRetries += s.droppedAfterRetries;
    r.rejected += s.rejected;
    r.lastError = s.lastError ?? r.lastError;
  }

  private client(agentId: string, agentName: string): Client {
    const existing = this.clients.get(agentId);
    if (existing) {
      this.clients.delete(agentId);
      this.clients.set(agentId, existing);
      return existing;
    }
    const client = this.factory(agentId, agentName);
    this.clients.set(agentId, client);
    if (this.clients.size > this.maxClients) {
      const [oldestId, oldest] = this.clients.entries().next().value!;
      this.clients.delete(oldestId);
      const done: Promise<unknown> = oldest.close(5000).then(() => {
        this.absorb(oldest.stats);
        this.retiring.delete(done);
      });
      this.retiring.add(done);
    }
    return client;
  }

  private guard(fn: () => void): void {
    try {
      fn();
    } catch (e) {
      this.error(`@undenia/openai-agents: ${errorName(e)}`);
    }
  }

  private error(message: string): void {
    this.counters.errors++;
    this.counters.lastError = message;
    try {
      this.options.onError?.(message);
    } catch {
      // a broken callback must not break the agent
    }
  }

  private agentOf(parentId: string | null, workflow: string | undefined): string {
    for (const source of this.agentFrom) {
      if (source === "agent") {
        let current = parentId;
        for (let seen = 0; current !== null && seen < 256; seen++) {
          const node = this.spans.get(current);
          if (!node) break;
          if (node.agent) return node.agent;
          current = node.parentId;
        }
      } else if (workflow) {
        return workflow;
      }
    }
    return this.defaultAgentId;
  }

  private record(span: AnySpan): void {
    const data = span.spanData as Record<string, unknown> & { type?: unknown };
    const type = data.type;
    const traceId = span.traceId;
    const spanId = span.spanId;
    const state = this.traces.get(traceId);
    // Children end before their parent: the parent chain is still known here.
    const node = this.spans.get(spanId);
    this.spans.delete(spanId);
    const parentId = node ? node.parentId : span.parentId;
    const info: SpanInfo = {
      traceId,
      spanId,
      parentId,
      startedAt: span.startedAt,
      endedAt: span.endedAt,
      error: span.error,
      workflow: state?.workflow ?? null,
      sdkVersion: this.sdkVersion,
    };
    let events: DeclaredEvent[] = [];
    if (type === "handoff") {
      this.remember(state, data, true);
    } else if (type === "guardrail") {
      this.remember(state, data, false);
      if (this.options.guardrailApprovals !== false) {
        const approval = guardrailApproval(data, info);
        if (approval) {
          events.push(approval);
          this.counters.guardrailsDenied++;
        }
      }
    } else {
      events = buildEvents(data, info);
      if (this.strictMode) this.learnServers(type, data);
      const token = events.length ? this.predeclared(type, info, data) : undefined;
      if (token !== undefined) events = responseOnly(events, token);
      if (events.length && state) {
        const pending = state.pending;
        state.pending = {};
        for (const event of events) Object.assign(event.data, pending);
      }
    }
    if (!events.length) {
      if (type !== "handoff" && type !== "guardrail") this.counters.spansIgnored++;
      return;
    }
    const agent = cut(this.agentOf(parentId, state?.workflow), MAX_AGENT_NAME_BYTES);
    const dropped = this.droppedSoFar();
    const client = this.client(cut(agent, MAX_AGENT_ID_BYTES), agent);
    for (const event of events) {
      // Chained with the event: a reader sees that earlier events never reached Undenia.
      if (dropped) event.data.connector_dropped = dropped;
      client.emit(event.kind, event.data);
    }
    this.counters.spansRecorded++;
  }

  private remember(state: TraceState | undefined, data: Record<string, unknown>, handoff: boolean): void {
    if (!state) return;
    const pending = state.pending;
    if (handoff) {
      for (const [attr, key] of [
        ["from_agent", "handoff_from"],
        ["to_agent", "handoff_to"],
      ] as const) {
        const value = data[attr];
        if (typeof value === "string" && value) pending[key] = cut(value, MAX_LABEL_BYTES);
      }
      return;
    }
    const name = data.name;
    if (typeof name !== "string" || !name) return;
    const label = cut(name, MAX_LABEL_BYTES);
    const checked = (pending.guardrails ??= []) as string[];
    if (!checked.includes(label) && checked.length < 32) checked.push(label);
    if (data.triggered === true) {
      const fired = (pending.guardrail_triggered ??= []) as string[];
      if (!fired.includes(label) && fired.length < 32) fired.push(label);
    }
  }
}
