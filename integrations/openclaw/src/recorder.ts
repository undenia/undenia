// SPDX-License-Identifier: Apache-2.0
/**
 * Sends declared events through the Undenia SDK: one SDK `Client` (bounded
 * queue, background batches) per declared agent, all sharing one transport,
 * plus a direct "send now and wait for the acknowledgement" path for strict
 * mode. Nothing here ever throws into OpenClaw.
 * @module
 */
import {
  canonicalize,
  Client,
  DEFAULT_ENDPOINT,
  formatTime,
  MAX_DECLARED_EVENT_BYTES,
  sanitizeData,
  SDK_NAME,
  type Transport,
  transportFromEndpoint,
  uuid7,
  VERSION,
} from "@undenia/sdk/node";

import type { Agent } from "./mapping.js";

/** Counters of a {@link Recorder}. */
export interface RecorderStats {
  /** Events handed to a client queue. */
  queued: number;
  /** Events accepted by the sensor or the gateway (queued and strict). */
  sent: number;
  /** Events lost: queue full, delivery failed after retries, rejected (closed or too large). */
  dropped: number;
  /** Strict declarations accepted in time. */
  strictAccepted: number;
  /** Strict declarations refused, failed or late: the tool call was blocked. */
  strictFailed: number;
  /** Internal errors caught (mapping, encoding, transport). */
  errors: number;
  lastError: string | null;
}

/** Options of {@link Recorder}. */
export interface RecorderOptions {
  endpoint?: string | undefined;
  token?: string | undefined;
  timeoutMs?: number | undefined;
  queueSize?: number;
  /** Clients kept in memory, one per declared agent (least recently used evicted). */
  maxClients?: number;
  /** Flush interval of the SDK clients, in milliseconds. */
  flushIntervalMs?: number;
  /** Replace the transport (tests, other runtimes). */
  transport?: Transport;
  onError?: (message: string) => void;
  env?: Readonly<Record<string, string | undefined>>;
}

interface ClientTotals {
  queued: number;
  sent: number;
  droppedQueueFull: number;
  droppedAfterRetries: number;
  rejected: number;
}

const ZERO: ClientTotals = { queued: 0, sent: 0, droppedQueueFull: 0, droppedAfterRetries: 0, rejected: 0 };

function errorName(e: unknown): string {
  if (e instanceof Error) return e.name;
  return typeof e;
}

/** Builds the transport the same way `createClient` of the SDK does. Throws on a bad endpoint or an unreadable CA file. */
export function buildTransport(options: RecorderOptions): Transport {
  if (options.transport) return options.transport;
  const env = options.env ?? process.env;
  const endpoint = options.endpoint ?? env.UNDENIA_ENDPOINT;
  const token = options.token ?? env.UNDENIA_TOKEN;
  return transportFromEndpoint(endpoint ?? DEFAULT_ENDPOINT, { token, ...(options.timeoutMs !== undefined ? { timeoutMs: options.timeoutMs } : {}) });
}

/** Declared-event sender for the plugin. */
export class Recorder {
  private readonly transport: Transport;
  private readonly clients = new Map<string, Client>();
  private readonly retired: ClientTotals = { ...ZERO };
  private readonly closing = new Set<Promise<unknown>>();
  private readonly options: RecorderOptions;
  private strictSent = 0;
  private strictLost = 0;
  private counters = { strictAccepted: 0, strictFailed: 0, errors: 0, lastError: null as string | null };
  private closed = false;

  constructor(options: RecorderOptions = {}) {
    this.options = options;
    this.transport = buildTransport(options);
  }

  /** A snapshot of the counters. */
  get stats(): RecorderStats {
    const t = this.totals();
    return {
      queued: t.queued,
      sent: t.sent + this.strictSent,
      dropped: this.dropped(t),
      strictAccepted: this.counters.strictAccepted,
      strictFailed: this.counters.strictFailed,
      errors: this.counters.errors,
      lastError: this.counters.lastError,
    };
  }

  /** Total number of events this process could not deliver so far (chained as `connector_dropped`). */
  droppedSoFar(): number {
    return this.dropped(this.totals());
  }

  /** Whether any client still has events to send. */
  get pending(): boolean {
    for (const c of this.clients.values()) {
      const s = c.stats;
      if (s.queued > s.sent + s.droppedAfterRetries) return true;
    }
    return false;
  }

  /** Record an internal error: counted, passed to `onError`, never thrown. */
  error(message: string): void {
    this.counters.errors++;
    this.counters.lastError = message;
    try {
      this.options.onError?.(message);
    } catch {
      // a broken callback must not break OpenClaw
    }
  }

  /** Queue one event for `agent`. Never throws; returns false if it was not queued. */
  emit(agent: Agent, kind: string, data: Record<string, unknown>): boolean {
    if (this.closed) {
      this.retired.rejected++;
      return false;
    }
    try {
      const withDrops = this.withDropCount(data);
      return this.client(agent).emit(kind, withDrops);
    } catch (e) {
      this.error(`emit ${kind} failed: ${errorName(e)}`);
      return false;
    }
  }

  /**
   * Send one event at once, bypassing the queue, and wait at most `timeoutMs`
   * for the sensor or the gateway to accept it (one attempt). Resolves true
   * only when it was accepted in time. Never rejects.
   */
  async sendNow(agent: Agent, kind: string, data: Record<string, unknown>, timeoutMs: number): Promise<boolean> {
    let encoded: Uint8Array;
    try {
      if (this.closed) throw new RangeError("recorder is closed");
      encoded = canonicalize({
        v: 1,
        type: "declared",
        id: uuid7(),
        time: formatTime(),
        kind,
        agent,
        data: sanitizeData(this.withDropCount(data)),
        sdk: { name: SDK_NAME, version: VERSION },
      });
      if (encoded.length > MAX_DECLARED_EVENT_BYTES) throw new RangeError("event too large");
    } catch (e) {
      this.strictLost++;
      this.counters.strictFailed++;
      this.error(`strict ${kind} not encoded: ${errorName(e)}`);
      return false;
    }
    let timer: ReturnType<typeof setTimeout> | undefined;
    const timeout = new Promise<"timeout">((resolve) => {
      timer = setTimeout(() => {
        resolve("timeout");
      }, timeoutMs);
    });
    try {
      const outcome = await Promise.race([this.transport.send([encoded]).then(() => "ok" as const), timeout]);
      if (outcome === "ok") {
        this.strictSent++;
        this.counters.strictAccepted++;
        return true;
      }
      this.error(`strict ${kind} not accepted within ${timeoutMs} ms`);
    } catch (e) {
      const message = e instanceof Error && e.name === "TransportError" ? e.message : errorName(e);
      this.error(`strict ${kind} not accepted: ${message}`);
    } finally {
      clearTimeout(timer);
    }
    this.strictLost++;
    this.counters.strictFailed++;
    return false;
  }

  /** Start sending what is queued now, without waiting (keeps a short-lived process alive until it is sent). */
  kick(): void {
    for (const c of this.clients.values()) {
      if (c.stats.queued > c.stats.sent + c.stats.droppedAfterRetries) {
        c.flush(this.options.timeoutMs ?? 5000).catch(() => undefined);
      }
    }
  }

  /** Wait until every queue is empty. Resolves false on timeout. */
  async flush(timeoutMs = 5000): Promise<boolean> {
    const results = await Promise.all([...this.clients.values()].map((c) => c.flush(timeoutMs)));
    return results.every(Boolean);
  }

  /** Flush, then refuse new events. Idempotent. */
  async close(timeoutMs = 5000): Promise<boolean> {
    this.closed = true;
    const clients = [...this.clients.values()];
    this.clients.clear();
    const results = await Promise.all(clients.map((c) => c.close(timeoutMs)));
    for (const c of clients) this.absorb(c);
    await Promise.all([...this.closing]);
    return results.every(Boolean);
  }

  // -- internals ------------------------------------------------------------------

  private client(agent: Agent): Client {
    const existing = this.clients.get(agent.id);
    if (existing) {
      this.clients.delete(agent.id);
      this.clients.set(agent.id, existing);
      return existing;
    }
    const client = new Client({
      agentId: agent.id,
      agentName: agent.name,
      transport: this.transport,
      queueSize: this.options.queueSize ?? 1000,
      flushIntervalMs: this.options.flushIntervalMs ?? 200,
      onError: (message) => {
        this.error(message);
      },
    });
    this.clients.set(agent.id, client);
    if (this.clients.size > (this.options.maxClients ?? 64)) {
      const [oldestId, oldest] = this.clients.entries().next().value as [string, Client];
      this.clients.delete(oldestId);
      this.absorbLater(oldest);
    }
    return client;
  }

  private absorbLater(client: Client): void {
    const p = client.close(this.options.timeoutMs ?? 5000).then(
      () => {
        this.absorb(client);
      },
      () => {
        this.absorb(client);
      },
    );
    this.closing.add(p);
    void p.finally(() => this.closing.delete(p));
  }

  private absorb(client: Client): void {
    const s = client.stats;
    this.retired.queued += s.queued;
    this.retired.sent += s.sent;
    this.retired.droppedQueueFull += s.droppedQueueFull;
    this.retired.droppedAfterRetries += s.droppedAfterRetries;
    this.retired.rejected += s.rejected;
  }

  private totals(): ClientTotals {
    const t = { ...this.retired };
    for (const c of this.clients.values()) {
      const s = c.stats;
      t.queued += s.queued;
      t.sent += s.sent;
      t.droppedQueueFull += s.droppedQueueFull;
      t.droppedAfterRetries += s.droppedAfterRetries;
      t.rejected += s.rejected;
    }
    return t;
  }

  private dropped(t: ClientTotals): number {
    return t.droppedQueueFull + t.droppedAfterRetries + t.rejected + this.strictLost;
  }

  private withDropCount(data: Record<string, unknown>): Record<string, unknown> {
    const dropped = this.droppedSoFar();
    return dropped > 0 ? { ...data, connector_dropped: dropped } : data;
  }
}
