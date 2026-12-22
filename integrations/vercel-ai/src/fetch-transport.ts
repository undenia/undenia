// SPDX-License-Identifier: Apache-2.0
/**
 * A transport to `undenia-gateway` built on `fetch`, for runtimes without
 * Node.js sockets (Vercel Edge Functions, Cloudflare Workers, Deno, Bun).
 * @module
 */
import { SDK_NAME, type Transport, TransportError, VERSION } from "@undenia/sdk";

/** Options of {@link FetchTransport}. */
export interface FetchTransportOptions {
  /** Gateway bearer token. */
  token?: string | undefined;
  /** Per-request timeout (default 5000 ms). */
  timeoutMs?: number;
  /** `fetch` implementation (default `globalThis.fetch`). */
  fetch?: typeof globalThis.fetch;
}

/**
 * POST `{"events":[...]}` to `<endpoint>/v1/declared` over HTTPS. Redirects
 * are not followed, credentials in the URL are refused, and the token never
 * appears in errors. TLS (version, certificate checks) is the runtime's.
 */
export class FetchTransport implements Transport {
  readonly url: string;
  private readonly token: string | undefined;
  private readonly timeoutMs: number;
  private readonly fetchFn: typeof globalThis.fetch;

  constructor(endpoint: string, options: FetchTransportOptions = {}) {
    let parsed: URL;
    try {
      parsed = new URL(endpoint);
    } catch {
      throw new RangeError("the gateway endpoint must be an https:// URL");
    }
    if (parsed.protocol !== "https:" || !parsed.hostname) throw new RangeError("the gateway endpoint must be an https:// URL");
    if (parsed.username || parsed.password) throw new RangeError("credentials must not be embedded in the endpoint URL");
    if (parsed.search || parsed.hash) throw new RangeError("the gateway endpoint must not have a query or a fragment");
    parsed.pathname = parsed.pathname.replace(/\/+$/, "") + "/v1/declared";
    this.url = parsed.href;
    this.token = options.token;
    this.timeoutMs = options.timeoutMs ?? 5000;
    const fetchFn = options.fetch ?? globalThis.fetch;
    if (typeof fetchFn !== "function") throw new TypeError("no fetch implementation available");
    this.fetchFn = fetchFn;
  }

  async send(batch: Uint8Array[]): Promise<void> {
    const decoder = new TextDecoder();
    const body = `{"events":[${batch.map((b) => decoder.decode(b)).join(",")}]}`;
    const headers: Record<string, string> = { "Content-Type": "application/json", "User-Agent": `${SDK_NAME}/${VERSION}` };
    if (this.token) headers.Authorization = `Bearer ${this.token}`;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      controller.abort();
    }, this.timeoutMs);
    let status: number;
    try {
      const res = await this.fetchFn.call(globalThis, this.url, { method: "POST", headers, body, redirect: "manual", signal: controller.signal });
      status = res.status;
      await res.body?.cancel().catch(() => undefined);
    } catch (e) {
      throw new TransportError(`fetch: ${controller.signal.aborted ? "timeout" : e instanceof Error ? e.name : "error"}`, true);
    } finally {
      clearTimeout(timer);
    }
    if (status < 200 || status >= 300) {
      throw new TransportError(`fetch: gateway answered ${status}`, [408, 425, 429].includes(status) || status >= 500);
    }
  }
}
