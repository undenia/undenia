// SPDX-License-Identifier: Apache-2.0
/**
 * The runtime-neutral part of the connector: the recorder that owns the SDK
 * clients, the language model middleware and the tool wrapper. It imports no
 * Node.js module, so it also runs on edge runtimes; the entry points
 * (`index.ts` for Node.js, `edge.ts` for edge runtimes) only choose how
 * events are sent.
 * @module
 */
import { type Client, type ClientStats, uuid7 } from "@undenia/sdk";

import {
  bag,
  type CallInfo,
  cut,
  type DeclaredEvent,
  DEFAULT_AGENT_ID,
  DEFAULT_MAX_STREAM_BYTES,
  generateContent,
  llmRequest,
  llmResponse,
  LOCAL_SERVER,
  MAX_AGENT_ID_BYTES,
  MAX_AGENT_NAME_BYTES,
  MAX_LABEL_BYTES,
  mcpCall,
  mcpResult,
  modelLabels,
  type Outcome,
  StreamAssembler,
  str,
  type ToolInfo,
} from "./mapping.js";

/** Builds the SDK client of one agent. */
export type ClientFactory = (agentId: string, agentName: string) => Client;

/** Options of a {@link Undenia} recorder. */
export interface UndeniaOptions {
  /** Builds one SDK client per agent id. The entry points provide a default. */
  clientFactory: ClientFactory;
  /** Agent id when neither the call nor the middleware names one (default `ai-sdk`). */
  defaultAgentId?: string;
  /** Called with a short message (never content) on each internal error. */
  onError?: (message: string) => void;
  /** Clients kept in memory, one per agent id (default 256). */
  maxClients?: number;
  /** AI SDK version written in `via.version`. */
  aiVersion?: string | undefined;
  /** Bytes of a streamed response kept in memory to hash it (default 32 MiB). */
  maxStreamBytes?: number;
}

/** Options of {@link Undenia.middleware}. */
export interface MiddlewareOptions {
  /** Agent id claimed for the calls of this model; a call's `providerOptions.undenia.agentId` wins. */
  agentId?: string;
  /** Human-readable agent name (defaults to the agent id). */
  agentName?: string;
}

/** Options of {@link Undenia.tools}. */
export interface ToolOptions {
  /** Agent id claimed for these tools' executions. */
  agentId?: string;
  agentName?: string;
  /** `server` of the `mcp.*` events (default `ai-sdk:local`); set it to the MCP server's name for MCP tools. */
  server?: string;
}

/** Counters of a recorder, plus the sum of its clients' counters. */
export interface ConnectorStats {
  modelCalls: number;
  toolCalls: number;
  errors: number;
  clients: number;
  queued: number;
  sent: number;
  droppedQueueFull: number;
  droppedAfterRetries: number;
  rejected: number;
  lastError: string | null;
}

/* eslint-disable @typescript-eslint/no-explicit-any --
 * The AI SDK changes its middleware types with each major release
 * (`LanguageModelV2Middleware` in 5, `V3` in 6, `V4` in 7). `any` keeps one
 * middleware object assignable to all three; the code reads members by name. */

/** Options the AI SDK passes to `wrapGenerate` / `wrapStream`. */
export interface WrapOptions {
  doGenerate: () => PromiseLike<any>;
  doStream: () => PromiseLike<any>;
  params: any;
  model: any;
}

/** A language model middleware for `wrapLanguageModel` (AI SDK 5, 6 and 7). */
export interface UndeniaLanguageModelMiddleware {
  /** `v4` (AI SDK 7); the AI SDK does not read it at run time. */
  readonly specificationVersion: any;
  wrapGenerate: (options: WrapOptions) => Promise<any>;
  wrapStream: (options: WrapOptions) => Promise<any>;
}
/* eslint-enable @typescript-eslint/no-explicit-any */

const WRAPPED: unique symbol = Symbol.for("undenia.ai-sdk.wrapped");

function errorName(e: unknown): string {
  return e instanceof Error ? e.name : typeof e;
}

function now(): number {
  return globalThis.performance.now();
}

function isAsyncIterable(value: unknown): value is AsyncIterable<unknown> {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as { then?: unknown }).then !== "function" &&
    typeof (value as { [Symbol.asyncIterator]?: unknown })[Symbol.asyncIterator] === "function"
  );
}

/** One model call in flight. Every method is safe: it never throws. */
class ModelCall {
  private done = false;
  private readonly started = now();

  constructor(
    private readonly recorder: Undenia,
    private readonly client: Client,
    private readonly info: CallInfo,
  ) {}

  finish(outcome: Outcome): void {
    if (this.done) return;
    this.done = true;
    this.recorder.guard(() => {
      this.recorder.send(this.client, [llmResponse(this.info, { ...outcome, durationMs: now() - this.started })]);
    });
  }

  generated(result: unknown): void {
    this.recorder.guard(() => {
      const r = bag(result);
      this.finish({ content: generateContent(r), usage: r.usage, finishReason: r.finishReason, response: r.response });
    });
  }

  /** Pass the stream through unchanged, keeping what is needed to hash the answer. */
  observe(stream: ReadableStream<unknown>, maxBytes: number): ReadableStream<unknown> {
    const assembler = new StreamAssembler(maxBytes);
    const reader = stream.getReader();
    const end = (extra: Partial<Outcome>): void => {
      this.recorder.guard(() => {
        const streamError: unknown = assembler.streamError;
        this.finish({
          content: assembler.content,
          usage: assembler.usage,
          finishReason: assembler.finishReason,
          response: assembler.response,
          tooLarge: assembler.tooLarge,
          ...(streamError !== undefined ? { error: streamError } : {}),
          ...extra,
        });
      });
    };
    return new ReadableStream<unknown>(
      {
        pull: async (controller) => {
          let next: ReadableStreamReadResult<unknown>;
          try {
            next = await reader.read();
          } catch (e) {
            end({ error: e });
            controller.error(e);
            return;
          }
          if (next.done) {
            end({});
            controller.close();
            return;
          }
          try {
            assembler.push(next.value);
          } catch (e) {
            this.recorder.error(`@undenia/ai-sdk: ${errorName(e)}`);
          }
          controller.enqueue(next.value);
        },
        cancel: async (reason) => {
          end({ aborted: true });
          await reader.cancel(reason);
        },
      },
      { highWaterMark: 0 },
    );
  }
}

/**
 * Records the model calls and tool executions of a Vercel AI SDK application
 * as Undenia declared events. Only hashes of prompts, responses, tool inputs
 * and outputs leave the process, and a failure inside the recorder never
 * reaches the application: errors are counted and passed to `onError`.
 */
export class Undenia {
  private readonly options: UndeniaOptions;
  private readonly defaultAgentId: string;
  private readonly maxClients: number;
  private readonly maxStreamBytes: number;
  private readonly clients = new Map<string, Client>();
  private readonly retired: ClientStats = { queued: 0, sent: 0, droppedQueueFull: 0, droppedAfterRetries: 0, rejected: 0, lastError: null };
  private readonly retiring = new Set<Promise<unknown>>();
  private readonly counters = { modelCalls: 0, toolCalls: 0, errors: 0, lastError: null as string | null };

  constructor(options: UndeniaOptions) {
    const defaultAgentId = options.defaultAgentId ?? DEFAULT_AGENT_ID;
    if (!defaultAgentId.trim()) throw new RangeError("defaultAgentId must not be empty");
    const maxClients = options.maxClients ?? 256;
    if (!Number.isInteger(maxClients) || maxClients < 1 || maxClients > 100_000) throw new RangeError("maxClients out of range");
    const maxStreamBytes = options.maxStreamBytes ?? DEFAULT_MAX_STREAM_BYTES;
    if (!Number.isInteger(maxStreamBytes) || maxStreamBytes < 0) throw new RangeError("maxStreamBytes out of range");
    if (typeof options.clientFactory !== "function") throw new TypeError("clientFactory must be a function");
    this.options = options;
    this.defaultAgentId = defaultAgentId.trim();
    this.maxClients = maxClients;
    this.maxStreamBytes = maxStreamBytes;
  }

  // -- public API -----------------------------------------------------------------

  /**
   * A language model middleware: `llm.request` before each call,
   * `llm.response` when it ends (for a streamed call, when the stream ends,
   * fails or is cancelled).
   *
   * ```ts
   * const model = wrapLanguageModel({ model: openai("gpt-4o"), middleware: undenia.middleware() });
   * ```
   */
  middleware(options: MiddlewareOptions = {}): UndeniaLanguageModelMiddleware {
    return {
      specificationVersion: "v4",
      wrapGenerate: async ({ doGenerate, params, model }: WrapOptions): Promise<unknown> => {
        const call = this.start(params, model, options, false);
        let result: unknown;
        try {
          result = await doGenerate();
        } catch (e) {
          call?.finish({ content: null, error: e });
          throw e;
        }
        call?.generated(result);
        return result;
      },
      wrapStream: async ({ doStream, params, model }: WrapOptions): Promise<unknown> => {
        const call = this.start(params, model, options, true);
        let result: unknown;
        try {
          result = await doStream();
        } catch (e) {
          call?.finish({ content: null, error: e });
          throw e;
        }
        if (!call) return result;
        try {
          const r = bag(result);
          if (!(r.stream instanceof ReadableStream)) {
            call.finish({ content: null });
            return result;
          }
          return { ...r, stream: call.observe(r.stream as ReadableStream<unknown>, this.maxStreamBytes) };
        } catch (e) {
          this.error(`@undenia/ai-sdk: ${errorName(e)}`);
          return result;
        }
      },
    };
  }

  /**
   * Wrap the `execute` function of each tool: `mcp.call` before it runs,
   * `mcp.result` when it returns, throws, or (for a tool that streams
   * preliminary results) when its last result is produced. Tools without
   * `execute` (provider-executed tools, tools run by the client) are returned
   * unchanged.
   */
  tools<T extends Record<string, unknown>>(tools: T, options: ToolOptions = {}): T {
    const out: Record<string, unknown> = {};
    for (const [name, tool] of Object.entries(tools)) {
      Object.defineProperty(out, name, { value: this.tool(name, tool, options), enumerable: true, writable: true, configurable: true });
    }
    return out as T;
  }

  /** Wrap one tool; see {@link Undenia.tools}. */
  tool<T>(name: string, tool: T, options: ToolOptions = {}): T {
    const t = tool as { execute?: unknown; [WRAPPED]?: true } | null;
    if (typeof t !== "object" || t === null || typeof t.execute !== "function" || t[WRAPPED]) return tool;
    const execute = t.execute as (this: unknown, input: unknown, opts: unknown) => unknown;
    const run = (input: unknown, opts: unknown): unknown => this.runTool(name, execute, t, input, opts, options);
    return { ...t, execute: run, [WRAPPED]: true } as T;
  }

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

  /**
   * Wait until every client has sent its queue; resolves false on timeout.
   * On serverless and edge platforms, call it before the function returns
   * (or pass it to `waitUntil`): the platform may freeze the process after
   * the response.
   */
  async flush(timeoutMs = 5000): Promise<boolean> {
    try {
      const results = await Promise.all([...this.clients.values()].map((c) => c.flush(timeoutMs)));
      return results.every(Boolean);
    } catch (e) {
      this.error(`@undenia/ai-sdk: ${errorName(e)}`);
      return false;
    }
  }

  /** Flush and close every client. The recorder can still be used afterwards (new clients are created). */
  async close(timeoutMs = 5000): Promise<boolean> {
    const clients = [...this.clients.values()];
    this.clients.clear();
    try {
      const results = await Promise.all(clients.map((c) => c.close(timeoutMs)));
      await Promise.all([...this.retiring]);
      return results.every(Boolean);
    } catch (e) {
      this.error(`@undenia/ai-sdk: ${errorName(e)}`);
      return false;
    } finally {
      for (const c of clients) this.absorb(c.stats);
    }
  }

  // -- internals (used by ModelCall) ----------------------------------------------------

  /** Run `fn`; count and report any error instead of throwing it. */
  guard(fn: () => void): void {
    try {
      fn();
    } catch (e) {
      this.error(`@undenia/ai-sdk: ${errorName(e)}`);
    }
  }

  error(message: string): void {
    this.counters.errors++;
    this.counters.lastError = message;
    try {
      this.options.onError?.(message);
    } catch {
      // a broken callback must not break the application
    }
  }

  send(client: Client, events: DeclaredEvent[]): void {
    const s = this.stats;
    const dropped = s.droppedQueueFull + s.droppedAfterRetries + s.rejected;
    for (const event of events) {
      // Chained with the event: a reader sees that earlier events never reached Undenia.
      if (dropped) event.data.connector_dropped = dropped;
      client.emit(event.kind, event.data);
    }
  }

  // -- private ------------------------------------------------------------------------------

  private start(params: unknown, model: unknown, options: MiddlewareOptions, stream: boolean): ModelCall | undefined {
    try {
      const labels = modelLabels(model);
      const claimed = str(bag(bag(bag(params).providerOptions).undenia).agentId);
      const client = this.clientFor(claimed ?? options.agentId, claimed ? undefined : options.agentName);
      const info: CallInfo = { ...labels, requestId: uuid7(), stream, aiVersion: this.options.aiVersion };
      this.counters.modelCalls++;
      this.send(client, [llmRequest(info, params)]);
      return new ModelCall(this, client, info);
    } catch (e) {
      this.error(`@undenia/ai-sdk: ${errorName(e)}`);
      return undefined;
    }
  }

  private runTool(
    name: string,
    execute: (this: unknown, input: unknown, opts: unknown) => unknown,
    self: unknown,
    input: unknown,
    opts: unknown,
    options: ToolOptions,
  ): unknown {
    let client: Client | undefined;
    let info: ToolInfo | undefined;
    const started = now();
    try {
      client = this.clientFor(options.agentId, options.agentName);
      info = {
        server: cut(str(options.server) ?? LOCAL_SERVER, MAX_LABEL_BYTES),
        tool: cut(str(name) ?? "unknown", MAX_LABEL_BYTES),
        callId: cut(str(bag(opts).toolCallId) ?? uuid7(), MAX_LABEL_BYTES),
        aiVersion: this.options.aiVersion,
      };
      this.counters.toolCalls++;
      this.send(client, [mcpCall(info, input)]);
    } catch (e) {
      this.error(`@undenia/ai-sdk: ${errorName(e)}`);
      client = undefined;
    }
    const result = (o: { output?: unknown; error?: unknown; preliminary?: number; aborted?: boolean }): void => {
      if (!client || !info) return;
      const c = client;
      const i = info;
      this.guard(() => {
        this.send(c, [mcpResult(i, input, { ...o, durationMs: now() - started })]);
      });
    };

    let value: unknown;
    try {
      value = execute.call(self, input, opts);
    } catch (e) {
      result({ error: e });
      throw e;
    }
    if (isAsyncIterable(value)) return this.iterate(value, result);
    if (typeof (value as { then?: unknown } | null)?.then === "function") {
      return Promise.resolve(value as PromiseLike<unknown>).then(
        (output) => {
          result({ output });
          return output;
        },
        (e: unknown) => {
          result({ error: e });
          throw e;
        },
      );
    }
    result({ output: value });
    return value;
  }

  /** Pass a tool's output stream through; its last value is the final result. */
  private async *iterate(
    source: AsyncIterable<unknown>,
    result: (o: { output?: unknown; error?: unknown; preliminary?: number; aborted?: boolean }) => void,
  ): AsyncGenerator<unknown, void, undefined> {
    let last: unknown;
    let n = 0;
    let finished = false;
    try {
      for await (const value of source) {
        last = value;
        n++;
        yield value;
      }
      finished = true;
      result({ output: last, preliminary: Math.max(0, n - 1) });
    } catch (e) {
      finished = true;
      result({ error: e, preliminary: n });
      throw e;
    } finally {
      if (!finished) result({ output: last, preliminary: n, aborted: true });
    }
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

  private clientFor(agentId: string | undefined, agentName: string | undefined): Client {
    const name = cut(str(agentId) ?? this.defaultAgentId, MAX_AGENT_NAME_BYTES);
    const id = cut(name, MAX_AGENT_ID_BYTES);
    const existing = this.clients.get(id);
    if (existing) {
      this.clients.delete(id);
      this.clients.set(id, existing);
      return existing;
    }
    const client = this.options.clientFactory(id, cut(str(agentName) ?? name, MAX_AGENT_NAME_BYTES));
    this.clients.set(id, client);
    if (this.clients.size > this.maxClients) {
      const [oldestId, oldest] = this.clients.entries().next().value!;
      this.clients.delete(oldestId);
      const done: Promise<unknown> = oldest
        .close(5000)
        .catch(() => false)
        .then(() => {
          this.absorb(oldest.stats);
          this.retiring.delete(done);
        });
      this.retiring.add(done);
    }
    return client;
  }
}
