// SPDX-License-Identifier: Apache-2.0
/**
 * The Mastra observability exporter that declares every model call and tool
 * call to Undenia.
 * @module
 */
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";

import type { Client, ClientStats } from "@undenia/sdk";
import { createClient } from "@undenia/sdk/node";

import {
  bag,
  buildEvents,
  cut,
  DEFAULT_AGENT_ID,
  MAX_AGENT_ID_BYTES,
  MAX_AGENT_NAME_BYTES,
  type MastraSpan,
  type SpanContext,
  SpanTypes,
  str,
} from "./mapping.js";

/** A Mastra tracing event (`TracingEvent` from `@mastra/core/observability`). */
export interface MastraTracingEvent {
  type: string;
  exportedSpan: MastraSpan;
}

/** Where the agent id comes from, in order: the enclosing agent run, the enclosing workflow run. */
export type AgentSource = "agent" | "workflow";

export type ClientFactory = (agentId: string, agentName: string) => Client;

/** Options of {@link UndeniaExporter}. */
export interface UndeniaExporterOptions {
  /** `unix://…`, `pipe://…` or `https://…`; defaults to `UNDENIA_ENDPOINT`, then the local sensor. */
  endpoint?: string;
  /** Gateway bearer token; defaults to `UNDENIA_TOKEN`. */
  token?: string;
  agentFrom?: readonly AgentSource[];
  /** Agent id when no source matches (default `mastra`). */
  defaultAgentId?: string;
  /** Clients kept in memory, one per agent (default 256). */
  maxClients?: number;
  /** Version of Mastra written in `via.version` (default: read from `@mastra/core`). */
  mastraVersion?: string;
  clientFactory?: ClientFactory;
  /** Called with a short message on each internal error. */
  onError?: (message: string) => void;
  /** Passed to each SDK client (queue size, timeouts…). */
  clientOptions?: { queueSize?: number; batchSize?: number; flushIntervalMs?: number; maxRetries?: number; timeoutMs?: number };
}

/** Counters of an exporter, plus the sum of its clients' counters. */
export interface ConnectorStats {
  spansRecorded: number;
  spansIgnored: number;
  errors: number;
  clients: number;
  queued: number;
  sent: number;
  droppedQueueFull: number;
  droppedAfterRetries: number;
  rejected: number;
  lastError: string | null;
}

/** What is kept of an open span: its links and labels, never its content. */
interface SpanNode {
  parentId: string | undefined;
  type: string;
  label: string | undefined;
  name: string | undefined;
  model: string | undefined;
  provider: string | undefined;
  streaming: boolean | undefined;
}

interface Context {
  agent?: SpanNode | undefined;
  generation?: SpanNode | undefined;
  workflow?: SpanNode | undefined;
  step?: SpanNode | undefined;
}

const MAX_SPANS = 100_000;
const AGENT_SOURCES: ReadonlySet<string> = new Set(["agent", "workflow"]);
const ENDED = "span_ended";
const STARTED = "span_started";
const UPDATED = "span_updated";

/** Version of the installed `@mastra/core`, or undefined when it cannot be read. */
export function mastraVersion(): string | undefined {
  try {
    const require = createRequire(import.meta.url);
    let dir = dirname(require.resolve("@mastra/core"));
    for (let i = 0; i < 6; i++) {
      try {
        const pkg = JSON.parse(readFileSync(join(dir, "package.json"), "utf8")) as { name?: unknown; version?: unknown };
        if (pkg.name === "@mastra/core" && typeof pkg.version === "string") return pkg.version;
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
 * Mastra observability exporter that declares model calls and tool calls
 * (local, MCP and provider-run) to Undenia.
 *
 * ```ts
 * import { Mastra } from "@mastra/core";
 * import { Observability } from "@mastra/observability";
 * import { UndeniaExporter } from "@undenia/mastra";
 *
 * export const mastra = new Mastra({
 *   agents: { weatherAgent },
 *   observability: new Observability({
 *     configs: { undenia: { serviceName: "my-app", exporters: [new UndeniaExporter()] } },
 *   }),
 * });
 * ```
 *
 * Only hashes of prompts, responses, tool arguments and results leave the
 * process. A failure inside the exporter never reaches the agent: Mastra
 * calls exporters without waiting for them, and every error is caught here.
 */
export class UndeniaExporter {
  readonly name = "undenia";
  private readonly options: UndeniaExporterOptions;
  private readonly agentFrom: readonly AgentSource[];
  private readonly defaultAgentId: string;
  private readonly maxClients: number;
  private readonly factory: ClientFactory;
  private readonly version: string | null;
  private readonly clients = new Map<string, Client>();
  private readonly spans = new Map<string, SpanNode>();
  /** `model_step` spans whose provider calls were already declared from their `model_inference` spans. */
  private readonly inferred = new Set<string>();
  private readonly retired: ClientStats = { queued: 0, sent: 0, droppedQueueFull: 0, droppedAfterRetries: 0, rejected: 0, lastError: null };
  private readonly retiring = new Set<Promise<unknown>>();
  private readonly counters = { spansRecorded: 0, spansIgnored: 0, errors: 0, lastError: null as string | null };

  constructor(options: UndeniaExporterOptions = {}) {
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
    this.version = options.mastraVersion ?? mastraVersion() ?? null;
  }

  // -- ObservabilityExporter ---------------------------------------------------------

  /** Mastra ≥ 1.x bus entry point; handled synchronously, never throws. */
  onTracingEvent(event: MastraTracingEvent): void {
    this.guard(() => {
      this.handle(event);
    });
  }

  /** Entry point of Mastra releases without the observability bus. */
  exportTracingEvent(event: MastraTracingEvent): Promise<void> {
    this.onTracingEvent(event);
    return Promise.resolve();
  }

  /** Mastra calls it once configured; nothing to do. */
  init(): void {
    // The exporter is ready as soon as it is built.
  }

  /** Wait until every client has sent its queue (Mastra `flush()`, for serverless runtimes). */
  async flush(timeoutMs = 5000): Promise<void> {
    await this.drain(timeoutMs);
  }

  /** Flush and close every client (Mastra `shutdown()`). The exporter can still be used afterwards. */
  async shutdown(timeoutMs = 5000): Promise<void> {
    await this.close(timeoutMs);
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
  async drain(timeoutMs = 5000): Promise<boolean> {
    const results = await Promise.all([...this.clients.values()].map((c) => c.flush(timeoutMs)));
    return results.every(Boolean);
  }

  /** Flush and close every client. Resolves false if a queue could not be sent in time. */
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
      this.error(`@undenia/mastra: ${errorName(e)}`);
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

  private handle(event: MastraTracingEvent): void {
    const span = event.exportedSpan;
    if (typeof span !== "object" || typeof span.id !== "string" || typeof span.traceId !== "string") {
      throw new TypeError("not a Mastra span");
    }
    if (event.type === STARTED || event.type === UPDATED) {
      this.remember(span);
    } else if (event.type === ENDED) {
      this.record(span);
    }
  }

  /** Keep the parent link and the labels of an open span (agent, workflow, step, model). */
  private remember(span: MastraSpan): void {
    const attrs = bag(span.attributes);
    const previous = this.spans.get(span.id);
    const node: SpanNode = {
      parentId: span.parentSpanId ?? previous?.parentId,
      type: span.type,
      label: str(span.entityId) ?? previous?.label,
      name: str(span.entityName) ?? previous?.name,
      model: str(attrs.model) ?? previous?.model,
      provider: str(attrs.provider) ?? previous?.provider,
      streaming: typeof attrs.streaming === "boolean" ? attrs.streaming : previous?.streaming,
    };
    if (previous) this.spans.delete(span.id);
    this.spans.set(span.id, node);
    while (this.spans.size > MAX_SPANS) this.spans.delete(this.spans.keys().next().value!);
  }

  /**
   * The enclosing agent run, model generation, workflow run and workflow step
   * of a span. With an agent run, the workflow and its step are read above it
   * only: an agent's own internal execution workflow is not the user's.
   */
  private context(parentId: string | undefined): Context {
    const below: Context = {};
    const above: Context = {};
    let agent: SpanNode | undefined;
    let current = parentId;
    for (let seen = 0; current !== undefined && seen < 256; seen++) {
      const node = this.spans.get(current);
      if (!node) break;
      const into = agent ? above : below;
      if (node.type === SpanTypes.AGENT_RUN) agent ??= node;
      else if (node.type === SpanTypes.MODEL_GENERATION && !agent) below.generation ??= node;
      else if (node.type === SpanTypes.WORKFLOW_STEP) into.step ??= node;
      else if (node.type === SpanTypes.WORKFLOW_RUN) into.workflow ??= node;
      current = node.parentId;
    }
    if (!agent) return below;
    return { agent, generation: below.generation, ...above };
  }

  private record(span: MastraSpan): void {
    const node = this.spans.get(span.id);
    this.spans.delete(span.id);
    const parentId = node?.parentId ?? span.parentSpanId;
    const type = span.type;
    if (type === SpanTypes.MODEL_INFERENCE && parentId) {
      this.inferred.add(parentId);
      while (this.inferred.size > MAX_SPANS) this.inferred.delete(this.inferred.values().next().value!);
    }
    if (type === SpanTypes.MODEL_STEP && this.inferred.delete(span.id)) {
      // Already declared, one pair per provider call, from its model_inference spans.
      return;
    }
    const found = this.context(parentId);
    const ctx: SpanContext = {
      parentId: parentId ?? null,
      model: node?.model ?? found.generation?.model ?? null,
      provider: node?.provider ?? found.generation?.provider ?? null,
      streaming: node?.streaming ?? found.generation?.streaming ?? null,
      workflow: found.workflow?.label ?? null,
      step: found.step?.label ?? null,
      mastraVersion: this.version,
    };
    const events = buildEvents(span, ctx);
    if (!events.length) {
      this.counters.spansIgnored++;
      return;
    }
    const agent = found.agent;
    let agentId: string | undefined;
    let agentName: string | undefined;
    for (const source of this.agentFrom) {
      if (source === "agent") {
        agentId = agent?.label ?? (span.parentEntityType === "agent" ? str(span.parentEntityId) : undefined);
        agentName = agent?.name ?? (span.parentEntityType === "agent" ? str(span.parentEntityName) : undefined);
      } else if (found.workflow?.label) {
        agentId = found.workflow.label;
        agentName = found.workflow.name;
      }
      if (agentId) break;
    }
    agentId = cut(agentId ?? this.defaultAgentId, MAX_AGENT_ID_BYTES);
    agentName = cut(agentName ?? agentId, MAX_AGENT_NAME_BYTES);
    const stats = this.stats;
    const dropped = stats.droppedQueueFull + stats.droppedAfterRetries + stats.rejected;
    const client = this.client(agentId, agentName);
    for (const event of events) {
      // Chained with the event: a reader sees that earlier events never reached Undenia.
      if (dropped) event.data.connector_dropped = dropped;
      client.emit(event.kind, event.data);
    }
    this.counters.spansRecorded++;
  }
}
