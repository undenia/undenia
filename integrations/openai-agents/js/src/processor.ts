// SPDX-License-Identifier: Apache-2.0
/**
 * The OpenAI Agents SDK tracing processor that declares every call to Undenia.
 * @module
 */
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";

import type { Trace, TracingProcessor } from "@openai/agents-core";
import type { Client, ClientStats } from "@undenia/sdk";
import { createClient } from "@undenia/sdk/node";

import {
  buildEvents,
  cut,
  type DeclaredEvent,
  DEFAULT_AGENT_ID,
  guardrailApproval,
  MAX_AGENT_ID_BYTES,
  MAX_AGENT_NAME_BYTES,
  MAX_LABEL_BYTES,
  type SpanInfo,
} from "./mapping.js";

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
  /** Passed to each SDK client (queue size, timeouts…). */
  clientOptions?: { queueSize?: number; batchSize?: number; flushIntervalMs?: number; maxRetries?: number; timeoutMs?: number };
}

/** Counters of a processor, plus the sum of its clients' counters. */
export interface ConnectorStats {
  spansRecorded: number;
  spansIgnored: number;
  guardrailsDenied: number;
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
export class UndeniaTracingProcessor implements TracingProcessor {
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
  private readonly counters = { spansRecorded: 0, spansIgnored: 0, guardrailsDenied: 0, errors: 0, lastError: null as string | null };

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
    const data = span.spanData as { type?: unknown };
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
    const stats = this.stats;
    const dropped = stats.droppedQueueFull + stats.droppedAfterRetries + stats.rejected;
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
