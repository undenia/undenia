// SPDX-License-Identifier: Apache-2.0
/**
 * The LangChain.js callback handler that declares every model and tool call to Undenia.
 * @module
 */
import { BaseCallbackHandler } from "@langchain/core/callbacks/base";
import type { Serialized } from "@langchain/core/load/serializable";
import type { BaseMessage } from "@langchain/core/messages";
import type { LLMResult } from "@langchain/core/outputs";
import type { ChainValues } from "@langchain/core/utils/types";
import { type Client, type ClientStats, DEFAULT_SEND_NOW_TIMEOUT_MS } from "@undenia/sdk";
import { createClient } from "@undenia/sdk/node";

import {
  AGENT_SOURCES,
  type AgentSource,
  cut,
  DEFAULT_AGENT_ID,
  DEFAULT_AGENT_SOURCES,
  type DeclaredEvent,
  errorName,
  hashValue,
  llmModel,
  llmProvider,
  requestBody,
  resolveAgent,
  responseBody,
  responseId,
  type RunContext,
  runExtra,
  tokenUsage,
  toolArgs,
  toolName,
  toolServer,
} from "./mapping.js";

/** Bounds of the in-memory maps: a run that never ends must not grow them forever. */
export const MAX_PENDING = 10_000;
export const MAX_CHAINS = 20_000;
const MAX_PARENT_WALK = 64;
const NODE_TAG = "graph:step:";
const GRAPH_CLASSES = new Set(["CompiledStateGraph", "CompiledGraph", "Pregel"]);
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Strict mode: Undenia did not accept the declaration, so the call was not made. */
export class UndeniaUnavailableError extends Error {
  override name = "UndeniaUnavailableError";
  constructor() {
    super("Undenia could not record this call (strict mode): the call was not made.");
  }
}

/** Builds the SDK client of one agent. */
export type ClientFactory = (agentId: string, agentName: string) => Client;

/** Options of {@link UndeniaCallbackHandler}. */
export interface UndeniaCallbackHandlerOptions {
  /** `unix://`, `pipe://` or `https://`; default `UNDENIA_ENDPOINT`, then the local sensor. */
  endpoint?: string;
  /** Gateway bearer token; default `UNDENIA_TOKEN`. */
  token?: string;
  /** Declare every event with this SDK client (and its agent); `agentFrom` is then not used. */
  client?: Client;
  /** Where the agent id comes from, first match wins. Default `["metadata", "graph", "runName"]`. */
  agentFrom?: readonly AgentSource[];
  /** Agent id when no source matches. Default `langchain`. */
  defaultAgentId?: string;
  /** Clients kept in memory, one per agent. Default 256. */
  maxClients?: number;
  /** Called with a short message on each internal error. */
  onError?: (message: string) => void;
  /** Builds the client of an agent (tests, custom transports). */
  clientFactory?: ClientFactory;
  /**
   * Declare each model and tool call before it starts with the SDK's
   * `Client.sendNow()`, and throw {@link UndeniaUnavailableError} (so the call
   * is not made) when Undenia does not accept it in time. Default false.
   */
  strict?: boolean;
  /** Strict mode: how long to wait for Undenia, in milliseconds. Default 2000. */
  strictTimeoutMs?: number;
  /** Passed to `createClient`: `queueSize`, `batchSize`, `flushIntervalMs`, `timeoutMs`… */
  clientOptions?: { queueSize?: number; batchSize?: number; flushIntervalMs?: number; maxRetries?: number; timeoutMs?: number };
}

/** Counters of a handler, plus the sum of its clients' counters. */
export interface ConnectorStats {
  llmCalls: number;
  toolCalls: number;
  unmatchedEnds: number;
  pendingEvicted: number;
  /** Strict mode: start events accepted before the call. */
  strictDeclared: number;
  /** Strict mode: calls refused because Undenia did not accept their start event. */
  strictRefused: number;
  errors: number;
  clients: number;
  queued: number;
  sent: number;
  droppedQueueFull: number;
  droppedAfterRetries: number;
  rejected: number;
  lastError: string | null;
}

interface Pending {
  kind: "llm" | "tool";
  client: Client;
  base: Record<string, unknown>;
  started: number;
  argsSha256: string;
  streamed: boolean;
}

interface Chain {
  name: string | undefined;
  parent: string | undefined;
  isNode: boolean;
  isGraph: boolean;
}

type Obj = Record<string, unknown>;

function asObj(value: unknown): Obj {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Obj) : {};
}

function isUuid(value: unknown): boolean {
  return typeof value === "string" && UUID_RE.test(value);
}

function lcVersion(metadata: Obj): string | undefined {
  const versions = asObj(metadata.versions);
  const v = versions["@langchain/core"];
  return typeof v === "string" ? v : undefined;
}

function zeroStats(): ClientStats {
  return { queued: 0, sent: 0, droppedQueueFull: 0, droppedAfterRetries: 0, rejected: 0, lastError: null };
}

/**
 * LangChain.js / LangGraph.js callback handler that declares each model and tool call to Undenia.
 *
 * ```ts
 * const handler = new UndeniaCallbackHandler();
 * await graph.invoke(inputs, { callbacks: [handler] });
 * ```
 *
 * Chat model and LLM runs become `llm.request` (at start) and
 * `llm.response` (at end or error); tool runs become `mcp.call` and
 * `mcp.result`. Only hashes of messages, prompts, generations, tool
 * arguments and results leave the process. Nothing the handler does can
 * throw into LangChain: errors are counted in {@link stats} and passed to `onError`.
 */
export class UndeniaCallbackHandler extends BaseCallbackHandler {
  name = "undenia";
  // Cheap and synchronous: awaiting it costs nothing and makes sure the
  // events are queued before `invoke` resolves (short-lived scripts).
  override awaitHandlers = true;

  private readonly fixed: Client | undefined;
  private readonly agentFrom: readonly AgentSource[];
  private readonly defaultAgentId: string;
  private readonly maxClients: number;
  private readonly factory: ClientFactory;
  private readonly onError: ((message: string) => void) | undefined;
  private readonly clients = new Map<string, Client>();
  private readonly pending = new Map<string, Pending>();
  private readonly chains = new Map<string, Chain>();
  private readonly retired: ClientStats = zeroStats();
  private readonly strict: boolean;
  private readonly strictTimeoutMs: number;
  private readonly counters = {
    llmCalls: 0,
    toolCalls: 0,
    unmatchedEnds: 0,
    pendingEvicted: 0,
    strictDeclared: 0,
    strictRefused: 0,
    errors: 0,
    lastError: null as string | null,
  };

  constructor(options: UndeniaCallbackHandlerOptions = {}) {
    super();
    const agentFrom = options.agentFrom ?? DEFAULT_AGENT_SOURCES;
    const unknown = agentFrom.filter((s) => !AGENT_SOURCES.has(s));
    if (unknown.length) throw new RangeError(`unknown agent sources: ${unknown.join(", ")}`);
    const defaultAgentId = options.defaultAgentId ?? DEFAULT_AGENT_ID;
    if (!defaultAgentId) throw new RangeError("defaultAgentId must not be empty");
    const maxClients = options.maxClients ?? 256;
    if (maxClients < 1 || maxClients > 100_000) throw new RangeError("maxClients out of range");
    const strictTimeoutMs = options.strictTimeoutMs ?? DEFAULT_SEND_NOW_TIMEOUT_MS;
    if (!Number.isFinite(strictTimeoutMs) || strictTimeoutMs <= 0) throw new RangeError("strictTimeoutMs must be positive");
    this.strict = options.strict ?? false;
    this.strictTimeoutMs = strictTimeoutMs;
    // LangChain re-throws a handler's error only when `raiseError` is set:
    // strict mode needs it to stop the call. Every other error is caught
    // inside the handler.
    this.raiseError = this.strict;
    this.fixed = options.client;
    this.agentFrom = [...agentFrom];
    this.defaultAgentId = defaultAgentId;
    this.maxClients = maxClients;
    this.onError = options.onError;
    this.factory =
      options.clientFactory ??
      ((agentId, agentName) =>
        createClient({
          agentId,
          agentName,
          ...options.clientOptions,
          ...(options.endpoint !== undefined ? { endpoint: options.endpoint } : {}),
          ...(options.token !== undefined ? { token: options.token } : {}),
          ...(options.onError !== undefined ? { onError: options.onError } : {}),
        }));
  }

  // -- chain runs: only used to know the LangGraph graph and node -------------

  override handleChainStart(
    chain: Serialized,
    _inputs: ChainValues,
    runId: string,
    runType?: string,
    tags?: string[],
    _metadata?: Record<string, unknown>,
    runName?: string,
    parentRunId?: string,
  ): void {
    try {
      // LangChain.js declares (runId, runType, tags, metadata, runName,
      // parentRunId) but its callback manager passes (runId, parentRunId,
      // tags, metadata, runType, runName): accept both.
      const parent: string | undefined = isUuid(runType) ? runType : isUuid(parentRunId) ? parentRunId : undefined;
      const nameArg = isUuid(parentRunId) ? runName : (parentRunId ?? runName);
      const ids = asObj(chain).id;
      const cls = Array.isArray(ids) ? (ids[ids.length - 1] as unknown) : undefined;
      const name = typeof nameArg === "string" ? nameArg : typeof asObj(chain).name === "string" ? (asObj(chain).name as string) : undefined;
      const isNode = (tags ?? []).some((t) => typeof t === "string" && t.startsWith(NODE_TAG));
      if (isNode && parent) {
        // LangGraph tags each node's run `graph:step:<n>`: the run above it is the graph.
        const above = this.chains.get(parent);
        if (above) above.isGraph = true;
      }
      this.chains.set(runId, { name, parent, isNode, isGraph: typeof cls === "string" && GRAPH_CLASSES.has(cls) });
      if (this.chains.size > MAX_CHAINS) {
        const oldest = this.chains.keys().next().value;
        if (oldest !== undefined) this.chains.delete(oldest);
      }
    } catch (e) {
      this.error(e);
    }
  }

  override handleChainEnd(_outputs: ChainValues, runId: string): void {
    this.chains.delete(runId);
  }

  override handleChainError(_err: unknown, runId: string): void {
    this.chains.delete(runId);
  }

  // -- model runs ---------------------------------------------------------------

  override handleChatModelStart(
    llm: Serialized,
    messages: BaseMessage[][],
    runId: string,
    parentRunId?: string,
    extraParams?: Record<string, unknown>,
    _tags?: string[],
    metadata?: Record<string, unknown>,
    runName?: string,
  ): Promise<void> | undefined {
    return this.llmStart(llm, () => requestBody(messages), "chat", runId, parentRunId, extraParams, metadata, runName);
  }

  override handleLLMStart(
    llm: Serialized,
    prompts: string[],
    runId: string,
    parentRunId?: string,
    extraParams?: Record<string, unknown>,
    _tags?: string[],
    metadata?: Record<string, unknown>,
    runName?: string,
  ): Promise<void> | undefined {
    return this.llmStart(llm, () => requestBody(undefined, prompts), "llm", runId, parentRunId, extraParams, metadata, runName);
  }

  override handleLLMNewToken(_token: string, _idx: unknown, runId: string): void {
    const pending = this.pending.get(runId);
    if (pending) pending.streamed = true;
  }

  override handleLLMEnd(output: LLMResult, runId: string): void {
    try {
      const pending = this.take(runId, "llm");
      if (!pending) return;
      const [tokensIn, tokensOut] = tokenUsage(output);
      const data: Obj = {
        ...pending.base,
        body_sha256: hashValue(responseBody(output)),
        tokens_in: tokensIn,
        tokens_out: tokensOut,
        duration_ms: Math.max(0, Math.round(performance.now() - pending.started)),
      };
      const id = responseId(output);
      if (id) data.response_id = id;
      if (pending.streamed) data.stream = true;
      this.emit(pending.client, { kind: "llm.response", data });
    } catch (e) {
      this.error(e);
    }
  }

  override handleLLMError(err: unknown, runId: string): void {
    try {
      const pending = this.take(runId, "llm");
      if (!pending) return;
      const data: Obj = {
        ...pending.base,
        body_sha256: hashValue(null),
        tokens_in: 0,
        tokens_out: 0,
        duration_ms: Math.max(0, Math.round(performance.now() - pending.started)),
        error: errorName(err),
      };
      if (pending.streamed) data.stream = true;
      this.emit(pending.client, { kind: "llm.response", data });
    } catch (e) {
      this.error(e);
    }
  }

  // -- tool runs ------------------------------------------------------------------

  override handleToolStart(
    tool: Serialized,
    input: string,
    runId: string,
    parentRunId?: string,
    _tags?: string[],
    metadata?: Record<string, unknown>,
    runName?: string,
    toolCallId?: string,
  ): Promise<void> | undefined {
    try {
      const meta = asObj(metadata);
      const context = this.context(parentRunId);
      const base: Obj = {
        ...runExtra(meta, context, parentRunId, lcVersion(meta)),
        server: toolServer(meta),
        tool: toolName(tool, runName),
        call_id: runId,
      };
      if (typeof toolCallId === "string" && toolCallId) base.tool_call_id = cut(toolCallId);
      const argsSha256 = hashValue(toolArgs(input));
      const client = this.clientFor(meta, context, runName);
      return this.start(client, { kind: "mcp.call", data: { ...base, args_sha256: argsSha256 } }, () => {
        this.remember(runId, { kind: "tool", client, base, started: performance.now(), argsSha256, streamed: false });
        this.counters.toolCalls++;
      });
    } catch (e) {
      this.error(e);
      return this.strict ? this.refuse() : undefined;
    }
  }

  override handleToolEnd(output: unknown, runId: string): void {
    try {
      const pending = this.take(runId, "tool");
      if (!pending) return;
      const data: Obj = {
        ...pending.base,
        args_sha256: pending.argsSha256,
        result_sha256: hashValue(output),
        duration_ms: Math.max(0, Math.round(performance.now() - pending.started)),
      };
      // The tool failed and LangChain turned the error into a ToolMessage.
      if (asObj(output).status === "error") data.tool_status = "error";
      this.emit(pending.client, { kind: "mcp.result", data });
    } catch (e) {
      this.error(e);
    }
  }

  override handleToolError(err: unknown, runId: string): void {
    try {
      const pending = this.take(runId, "tool");
      if (!pending) return;
      this.emit(pending.client, {
        kind: "mcp.result",
        data: {
          ...pending.base,
          args_sha256: pending.argsSha256,
          result_sha256: hashValue(null),
          duration_ms: Math.max(0, Math.round(performance.now() - pending.started)),
          error: errorName(err),
        },
      });
    } catch (e) {
      this.error(e);
    }
  }

  // -- public helpers -----------------------------------------------------------

  /** A snapshot of the counters. */
  get stats(): ConnectorStats {
    const clients = this.allClients();
    const out: ConnectorStats = { ...this.counters, clients: clients.length, ...zeroStats() };
    out.lastError = this.counters.lastError;
    for (const s of [this.retired, ...clients.map((c) => c.stats)]) {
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
    const results = await Promise.all(this.allClients().map((c) => c.flush(timeoutMs)));
    return results.every(Boolean);
  }

  /** Flush and close the clients the handler created (not a client passed to it). */
  async close(timeoutMs = 5000): Promise<boolean> {
    const clients = [...this.clients.values()];
    this.clients.clear();
    const results = await Promise.all(clients.map((c) => c.close(timeoutMs)));
    if (this.fixed) results.push(await this.fixed.flush(timeoutMs));
    for (const c of clients) this.absorb(c.stats);
    return results.every(Boolean);
  }

  // -- internals ------------------------------------------------------------------

  private allClients(): Client[] {
    const clients = [...this.clients.values()];
    if (this.fixed) clients.push(this.fixed);
    return clients;
  }

  private llmStart(
    llm: Serialized,
    body: () => unknown,
    callType: "chat" | "llm",
    runId: string,
    parentRunId: string | undefined,
    extraParams: Record<string, unknown> | undefined,
    metadata: Record<string, unknown> | undefined,
    runName: string | undefined,
  ): Promise<void> | undefined {
    try {
      const meta = asObj(metadata);
      const params = asObj(asObj(extraParams).invocation_params);
      const context = this.context(parentRunId);
      const base: Obj = {
        ...runExtra(meta, context, parentRunId, lcVersion(meta)),
        provider: llmProvider(meta, llm),
        model: llmModel(meta, params, llm),
        request_id: runId,
        call_type: callType,
      };
      const client = this.clientFor(meta, context, runName);
      return this.start(client, { kind: "llm.request", data: { ...base, body_sha256: hashValue(body()), tokens_in: 0, tokens_out: 0 } }, () => {
        this.remember(runId, { kind: "llm", client, base, started: performance.now(), argsSha256: "", streamed: false });
        this.counters.llmCalls++;
      });
    } catch (e) {
      this.error(e);
      return this.strict ? this.refuse() : undefined;
    }
  }

  /**
   * Declare a start event. Default mode: queued, synchronous. Strict mode:
   * sent with `Client.sendNow()`; the returned promise rejects with
   * {@link UndeniaUnavailableError} when Undenia does not accept it, which
   * LangChain re-throws (`raiseError`), so the call is not made.
   */
  private start(client: Client, event: DeclaredEvent, accepted: () => void): Promise<void> | undefined {
    if (!this.strict) {
      this.emit(client, event);
      accepted();
      return undefined;
    }
    event.data.declared_before_call = true;
    const dropped = this.droppedSoFar();
    if (dropped) event.data.connector_dropped = dropped;
    return client.sendNow(event.kind, event.data, { timeoutMs: this.strictTimeoutMs }).then(
      () => {
        this.counters.strictDeclared++;
        accepted();
      },
      (e: unknown) => {
        this.error(e);
        return this.refuse();
      },
    );
  }

  private refuse(): Promise<never> {
    this.counters.strictRefused++;
    return Promise.reject(new UndeniaUnavailableError());
  }

  private context(parentRunId: string | undefined): RunContext {
    let current = parentRunId;
    for (let i = 0; i < MAX_PARENT_WALK && current; i++) {
      const chain = this.chains.get(current);
      if (!chain) break;
      if (chain.isNode) {
        const above = chain.parent ? this.chains.get(chain.parent) : undefined;
        return { node: chain.name, graph: above?.isGraph ? above.name : undefined };
      }
      current = chain.parent;
    }
    return {};
  }

  private clientFor(meta: Obj, context: RunContext, runName: unknown): Client {
    if (this.fixed) return this.fixed;
    const [agentId, agentName] = resolveAgent(meta, context, runName, this.agentFrom, this.defaultAgentId);
    return this.client(agentId, agentName);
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
      const [oldestId, oldest] = this.clients.entries().next().value as [string, Client];
      this.clients.delete(oldestId);
      void oldest.close(5000).then(() => {
        this.absorb(oldest.stats);
      });
    }
    return client;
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

  private remember(runId: string, pending: Pending): void {
    this.pending.set(runId, pending);
    if (this.pending.size > MAX_PENDING) {
      const oldest = this.pending.keys().next().value;
      if (oldest !== undefined) this.pending.delete(oldest);
      this.counters.pendingEvicted++;
    }
  }

  private take(runId: string, kind: Pending["kind"]): Pending | undefined {
    const pending = this.pending.get(runId);
    if (pending?.kind !== kind) {
      this.counters.unmatchedEnds++;
      return undefined;
    }
    this.pending.delete(runId);
    return pending;
  }

  private droppedSoFar(): number {
    const s = this.stats;
    return s.droppedQueueFull + s.droppedAfterRetries + s.rejected;
  }

  private emit(client: Client, event: DeclaredEvent): void {
    const dropped = this.droppedSoFar();
    // Chained with the event: a reader sees that earlier events never reached Undenia.
    if (dropped) event.data.connector_dropped = dropped;
    client.emit(event.kind, event.data);
  }

  private error(e: unknown): void {
    const name = e instanceof Error ? e.constructor.name || e.name : typeof e;
    const message = `@undenia/langchain: ${name}`;
    this.counters.errors++;
    this.counters.lastError = message;
    if (this.onError) {
      try {
        this.onError(message);
      } catch {
        // A broken callback must not break LangChain.
      }
    }
  }
}
