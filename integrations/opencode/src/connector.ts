// SPDX-License-Identifier: Apache-2.0
/**
 * The connector: OpenCode hooks → Undenia declared events.
 *
 * - `tool.execute.before` → `mcp.call`; `tool.execute.after` → `mcp.result`.
 * - A tool that fails throws inside OpenCode and `tool.execute.after` is not
 *   called: the `mcp.result` (with `error`) comes from the tool part's
 *   `message.part.updated` event. A finished tool part whose call was never
 *   seen by `tool.execute.before` (a code path that bypasses plugin hooks) is
 *   declared from the event too, marked `declared_from: "event"`.
 * - `permission.ask` and permission events → `approval.requested` / `approval.decided`.
 *
 * Failure behaviour: every hook catches everything; errors are counted and
 * passed to `onError`; the host tool always proceeds, except in strict mode
 * where `tool.execute.before` throws when the `mcp.call` is not accepted in time.
 * @module
 */
import {
  canonicalize,
  type Client,
  contentSha256,
  formatTime,
  sanitizeData,
  SDK_NAME,
  type Transport,
  uuid7,
  VERSION as SDK_VERSION,
} from "@undenia/sdk";
import { createClient, DEFAULT_ENDPOINT, transportFromEndpoint } from "@undenia/sdk/node";

import {
  approvalDecidedData,
  approvalRequestedData,
  callData,
  HIDDEN_AGENTS,
  type PermissionInfo,
  permissionOf,
  permissionReplyOf,
  resultData,
  resultFacts,
  resultValue,
  type SessionContext,
  toolPartOf,
  type Via,
} from "./mapping.js";
import { resolveOptions, type ResolvedOptions, type UndeniaOptions } from "./options.js";

/** Raised by `tool.execute.before` in strict mode; OpenCode reports it as the tool's error. */
export class StrictModeError extends Error {
  override name = "StrictModeError";
}

/** Counters of the connector (on top of each SDK client's own). */
export interface ConnectorStats {
  /** Errors caught inside the connector. */
  errors: number;
  /** Strict mode: calls refused because Undenia did not accept the `mcp.call`. */
  strictRefused: number;
  /** Events built from tool part events (hooks bypassed or tool failed). */
  fromEvents: number;
  /** Events the SDK clients dropped or could not deliver, plus strict failures. */
  dropped: number;
}

interface Pending {
  tool: string;
  argsSha256: string;
  sessionId: string;
}

interface Session {
  agent: string | undefined;
  parentSessionId: string | undefined;
}

const MAX_SESSIONS = 1024;
const MAX_PENDING = 4096;
const MAX_CLIENTS = 32;
const MAX_DONE = 8192;

/** A bounded map that forgets the oldest entries. */
class Bounded<K, V> extends Map<K, V> {
  constructor(private readonly limit: number) {
    super();
  }
  override set(key: K, value: V): this {
    if (this.has(key)) this.delete(key);
    super.set(key, value);
    while (this.size > this.limit) {
      const first = this.keys().next();
      if (first.done) break;
      this.delete(first.value);
    }
    return this;
  }
}

function errorName(e: unknown): string {
  return e instanceof Error ? e.name : typeof e;
}

/** Hooks in the shape OpenCode expects (`Hooks` of `@opencode-ai/plugin`). */
export interface ConnectorHooks {
  event: (input: { event: unknown }) => Promise<void>;
  config: (input: unknown) => Promise<void>;
  "chat.message": (input: { sessionID: string; agent?: string }, output: { message?: unknown }) => Promise<void>;
  "chat.params": (input: { sessionID: string; agent: string }, output: unknown) => Promise<void>;
  "permission.ask": (input: unknown, output: { status: string }) => Promise<void>;
  "tool.execute.before": (input: { tool: string; sessionID: string; callID: string }, output: { args: unknown }) => Promise<void>;
  "tool.execute.after": (input: { tool: string; sessionID: string; callID: string; args?: unknown }, output: unknown) => Promise<void>;
  dispose: () => Promise<void>;
}

/** One connector per OpenCode process. */
export class Connector {
  readonly options: ResolvedOptions;
  /** One SDK client per claimed agent id; at most MAX_CLIENTS + 1 (the base id), never evicted. */
  private readonly clients = new Map<string, Client>();
  private readonly sessions = new Bounded<string, Session>(MAX_SESSIONS);
  private readonly pending = new Bounded<string, Pending>(MAX_PENDING);
  /** Calls whose result is declared, or declared from an event: never declared twice. */
  private readonly done = new Bounded<string, true>(MAX_DONE);
  private readonly permissions = new Bounded<string, PermissionInfo>(MAX_PENDING);
  private readonly mcpServers = new Set<string>();
  private readonly counters: ConnectorStats = { errors: 0, strictRefused: 0, fromEvents: 0, dropped: 0 };
  private readonly onError: ((message: string) => void) | undefined;
  private readonly transport: Transport | undefined;
  private strictTransport: Transport | undefined;
  private readonly queueSize: number | undefined;
  private readonly flushIntervalMs: number | undefined;
  private opencodeVersion = "unknown";

  constructor(options: UndeniaOptions = {}, config: Record<string, unknown> = {}, env: Record<string, string | undefined> = process.env) {
    this.options = resolveOptions(options, config, env);
    this.onError = options.onError;
    this.transport = options.transport;
    this.strictTransport = options.strictTransport;
    this.queueSize = options.queueSize;
    this.flushIntervalMs = options.flushIntervalMs;
  }

  /** A snapshot of the counters. */
  get stats(): ConnectorStats {
    return { ...this.counters, dropped: this.droppedTotal() };
  }

  /** The OpenCode version, from the first session event seen. */
  get version(): string {
    return this.opencodeVersion;
  }

  /** MCP server names known from the configuration. */
  addMcpServers(names: Iterable<string>): void {
    for (const n of names) if (typeof n === "string" && n) this.mcpServers.add(n);
  }

  // -- hooks ---------------------------------------------------------------------

  /** The hooks to return from the plugin function. */
  hooks(): ConnectorHooks {
    return {
      event: ({ event }) =>
        this.guarded(() => {
          this.onEvent(event);
        }),
      config: (config) =>
        this.guarded(() => {
          const mcp = config !== null && typeof config === "object" ? (config as { mcp?: unknown }).mcp : undefined;
          if (mcp !== null && typeof mcp === "object") this.addMcpServers(Object.keys(mcp));
        }),
      "chat.message": (input, output) =>
        this.guarded(() => {
          const message = output.message as { agent?: unknown } | undefined;
          const agent = typeof input.agent === "string" ? input.agent : typeof message?.agent === "string" ? message.agent : undefined;
          this.noteAgent(input.sessionID, agent);
        }),
      "chat.params": (input) =>
        this.guarded(() => {
          this.noteAgent(input.sessionID, input.agent);
        }),
      "permission.ask": (input) =>
        this.guarded(() => {
          this.onPermissionAsked(input);
        }),
      "tool.execute.before": (input, output) => this.beforeTool(input, output),
      "tool.execute.after": (input, output) =>
        this.guarded(() => {
          this.afterTool(input, output);
        }),
      dispose: async () => {
        await this.close();
      },
    };
  }

  /** Flush every client. Never throws. */
  async flush(timeoutMs = 2000): Promise<boolean> {
    try {
      const results = await Promise.all([...this.clients.values()].map((c) => c.flush(timeoutMs)));
      return results.every(Boolean);
    } catch (e) {
      this.record(`flush failed: ${errorName(e)}`);
      return false;
    }
  }

  /** Flush and close every client. Never throws. */
  async close(timeoutMs = 2000): Promise<boolean> {
    try {
      const results = await Promise.all([...this.clients.values()].map((c) => c.close(timeoutMs)));
      return results.every(Boolean);
    } catch (e) {
      this.record(`close failed: ${errorName(e)}`);
      return false;
    }
  }

  // -- tools -----------------------------------------------------------------------

  private async beforeTool(input: { tool: string; sessionID: string; callID: string }, output: { args: unknown }): Promise<void> {
    let data: Record<string, unknown> | undefined;
    let agentId = this.options.agentId;
    try {
      const argsSha256 = contentSha256(output.args ?? {});
      this.pending.set(input.callID, { tool: input.tool, argsSha256, sessionId: input.sessionID });
      const ctx = this.context(input.sessionID);
      agentId = this.agentIdFor(ctx);
      data = callData({ toolName: input.tool, callId: input.callID, argsSha256, mcpServers: this.mcpServers, ctx, via: this.via() });
      if (!this.options.strict) {
        this.emit(agentId, "mcp.call", data);
        return;
      }
    } catch (e) {
      this.record(`tool.execute.before: ${errorName(e)}`);
      if (!this.options.strict) return;
    }
    // Strict mode: the call proceeds only if Undenia accepted its mcp.call.
    let accepted = false;
    if (data) {
      try {
        accepted = await this.sendNow(agentId, "mcp.call", { ...data, declared_before_call: true });
      } catch (e) {
        this.record(`strict send: ${errorName(e)}`);
      }
    }
    if (!accepted) {
      this.counters.strictRefused++;
      this.pending.delete(input.callID);
      this.done.set(input.callID, true);
      throw new StrictModeError(
        "Undenia strict mode: this tool call was blocked because its evidence could not be recorded (Undenia unreachable or too slow).",
      );
    }
  }

  private afterTool(input: { tool: string; sessionID: string; callID: string; args?: unknown }, output: unknown): void {
    if (this.done.has(input.callID)) return;
    const pending = this.pending.get(input.callID);
    this.pending.delete(input.callID);
    this.done.set(input.callID, true);
    const argsSha256 = pending?.argsSha256 ?? contentSha256(input.args ?? {});
    const ctx = this.context(input.sessionID);
    this.emit(
      this.agentIdFor(ctx),
      "mcp.result",
      resultData({
        toolName: input.tool,
        callId: input.callID,
        argsSha256,
        result: resultValue(output),
        facts: resultFacts(output),
        mcpServers: this.mcpServers,
        ctx,
        via: this.via(),
      }),
    );
  }

  private onToolPart(event: unknown): void {
    const part = toolPartOf(event);
    if (!part || this.done.has(part.callId)) return;
    const pending = this.pending.get(part.callId);
    if (pending && part.status === "completed") return; // tool.execute.after declares it
    const ctx = this.context(part.sessionId);
    const agentId = this.agentIdFor(ctx);
    const via = this.via();
    const argsSha256 = pending?.argsSha256 ?? contentSha256(part.input);
    if (!pending) {
      // The call bypassed tool.execute.before: declare it now, from the event.
      this.emit(agentId, "mcp.call", {
        ...callData({ toolName: part.tool, callId: part.callId, argsSha256, mcpServers: this.mcpServers, ctx, via }),
        declared_from: "event",
      });
      this.counters.fromEvents++;
    }
    this.pending.delete(part.callId);
    this.done.set(part.callId, true);
    const data = resultData({
      toolName: part.tool,
      callId: part.callId,
      argsSha256,
      result: part.result,
      facts: part.facts,
      error: part.status === "error",
      startedAt: part.startedAt,
      endedAt: part.endedAt,
      mcpServers: this.mcpServers,
      ctx,
      via,
    });
    this.emit(agentId, "mcp.result", pending ? data : { ...data, declared_from: "event" });
    this.counters.fromEvents++;
  }

  // -- approvals -------------------------------------------------------------------

  private onPermissionAsked(value: unknown): void {
    if (!this.options.approvals) return;
    const p = permissionOf(value);
    if (!p || this.permissions.has(p.id)) return;
    this.permissions.set(p.id, p);
    const ctx = this.context(p.sessionId);
    this.emit(this.agentIdFor(ctx), "approval.requested", approvalRequestedData(p, ctx, this.via()));
  }

  private onPermissionReplied(event: unknown): void {
    if (!this.options.approvals) return;
    const reply = permissionReplyOf(event);
    if (!reply) return;
    const asked = this.permissions.get(reply.id);
    this.permissions.delete(reply.id);
    const ctx = this.context(reply.sessionId);
    this.emit(
      this.agentIdFor(ctx),
      "approval.decided",
      approvalDecidedData({
        id: reply.id,
        permission: asked?.permission,
        decision: reply.decision,
        approver: this.options.approver,
        callId: asked?.callId,
        ctx,
        via: this.via(),
      }),
    );
  }

  // -- events and identity --------------------------------------------------------

  private onEvent(event: unknown): void {
    if (event === null || typeof event !== "object") return;
    const { type, properties } = event as { type?: unknown; properties?: unknown };
    const props = properties !== null && typeof properties === "object" ? (properties as Record<string, unknown>) : {};
    switch (type) {
      case "session.created":
      case "session.updated":
        this.onSessionInfo(props.info);
        break;
      case "message.updated":
        this.onMessageInfo(props.info);
        break;
      case "message.part.updated":
        this.onToolPart(event);
        break;
      case "permission.updated":
      case "permission.asked":
        this.onPermissionAsked(props);
        break;
      case "permission.replied":
        this.onPermissionReplied(event);
        break;
      case "session.idle":
        void this.flush();
        break;
      default:
        break;
    }
  }

  private onSessionInfo(info: unknown): void {
    if (info === null || typeof info !== "object") return;
    const i = info as { id?: unknown; parentID?: unknown; version?: unknown; agent?: unknown };
    if (typeof i.version === "string" && i.version && this.opencodeVersion === "unknown") this.opencodeVersion = i.version.slice(0, 64);
    if (typeof i.id !== "string" || !i.id) return;
    const s = this.sessions.get(i.id) ?? { agent: undefined, parentSessionId: undefined };
    if (typeof i.parentID === "string" && i.parentID) s.parentSessionId = i.parentID;
    if (typeof i.agent === "string" && i.agent && !HIDDEN_AGENTS.has(i.agent)) s.agent ??= i.agent;
    this.sessions.set(i.id, s);
  }

  private onMessageInfo(info: unknown): void {
    if (info === null || typeof info !== "object") return;
    const i = info as { role?: unknown; sessionID?: unknown; agent?: unknown; mode?: unknown };
    if (i.role !== "user" || typeof i.sessionID !== "string") return;
    this.noteAgent(i.sessionID, typeof i.agent === "string" ? i.agent : typeof i.mode === "string" ? i.mode : undefined);
  }

  private noteAgent(sessionId: unknown, agent: unknown): void {
    if (typeof sessionId !== "string" || !sessionId || typeof agent !== "string" || !agent || HIDDEN_AGENTS.has(agent)) return;
    const s = this.sessions.get(sessionId) ?? { agent: undefined, parentSessionId: undefined };
    s.agent = agent.slice(0, 128);
    this.sessions.set(sessionId, s);
  }

  private context(sessionId: string): SessionContext {
    const s = this.sessions.get(sessionId);
    return { sessionId, agent: s?.agent, parentSessionId: s?.parentSessionId };
  }

  private agentIdFor(ctx: SessionContext): string {
    return ctx.agent ? `${this.options.agentId}/${ctx.agent}`.slice(0, 256) : this.options.agentId;
  }

  private via(): Via {
    return { name: "opencode", version: this.opencodeVersion };
  }

  // -- sending ---------------------------------------------------------------------

  private client(agentId: string): Client {
    let c = this.clients.get(agentId);
    if (c) return c;
    if (this.clients.size >= MAX_CLIENTS && agentId !== this.options.agentId) return this.client(this.options.agentId);
    c = createClient({
      agentId,
      agentName: agentId === this.options.agentId ? "OpenCode" : `OpenCode (${agentId.slice(this.options.agentId.length + 1)})`,
      ...(this.options.endpoint ? { endpoint: this.options.endpoint } : {}),
      ...(this.options.token ? { token: this.options.token } : {}),
      ...(this.transport ? { transport: this.transport } : {}),
      ...(this.queueSize ? { queueSize: this.queueSize } : {}),
      ...(this.flushIntervalMs ? { flushIntervalMs: this.flushIntervalMs } : {}),
      onError: (m) => {
        this.notify(m);
      },
    });
    this.clients.set(agentId, c);
    return c;
  }

  private droppedTotal(): number {
    let n = this.counters.dropped;
    for (const c of this.clients.values()) {
      const s = c.stats;
      n += s.droppedQueueFull + s.droppedAfterRetries + s.rejected;
    }
    return n;
  }

  private withDropped(data: Record<string, unknown>): Record<string, unknown> {
    const dropped = this.droppedTotal();
    return dropped > 0 ? { ...data, connector_dropped: dropped } : data;
  }

  private emit(agentId: string, kind: string, data: Record<string, unknown>): void {
    try {
      this.client(agentId).emit(kind, this.withDropped(data));
    } catch (e) {
      this.counters.dropped++;
      this.record(`emit ${kind}: ${errorName(e)}`);
    }
  }

  /**
   * Send one declared event at once, bypassing the queue (one attempt, bounded
   * by `strictTimeoutMs`). True only when the transport accepted it.
   */
  async sendNow(agentId: string, kind: string, data: Record<string, unknown>): Promise<boolean> {
    const envelope = {
      v: 1,
      type: "declared",
      id: uuid7(),
      time: formatTime(),
      kind,
      agent: { ...this.client(agentId).agent },
      data: sanitizeData(this.withDropped(data)),
      sdk: { name: SDK_NAME, version: SDK_VERSION },
    };
    const encoded = canonicalize(envelope);
    this.strictTransport ??=
      this.transport ??
      transportFromEndpoint(this.options.endpoint ?? process.env.UNDENIA_ENDPOINT ?? DEFAULT_ENDPOINT, {
        token: this.options.token,
        timeoutMs: this.options.strictTimeoutMs,
      });
    let timer: ReturnType<typeof setTimeout> | undefined;
    const timeout = new Promise<never>((_, reject) => {
      timer = setTimeout(() => {
        reject(new Error("timeout"));
      }, this.options.strictTimeoutMs);
    });
    try {
      await Promise.race([this.strictTransport.send([encoded]), timeout]);
      return true;
    } catch (e) {
      this.counters.dropped++;
      this.record(`strict send failed: ${e instanceof Error ? e.message : "error"}`);
      return false;
    } finally {
      clearTimeout(timer);
    }
  }

  // -- errors ----------------------------------------------------------------------

  private guarded(fn: () => void): Promise<void> {
    try {
      fn();
    } catch (e) {
      this.record(`hook failed: ${errorName(e)}`);
    }
    return Promise.resolve();
  }

  private record(message: string): void {
    this.counters.errors++;
    this.notify(message);
  }

  private notify(message: string): void {
    try {
      this.onError?.(message);
    } catch {
      // an error callback must never break the host tool
    }
  }
}

/** Build a connector; see {@link UndeniaOptions}. */
export function createConnector(options: UndeniaOptions = {}, config: Record<string, unknown> = {}): Connector {
  return new Connector(options, config);
}
