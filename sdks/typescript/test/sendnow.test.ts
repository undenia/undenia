// SPDX-License-Identifier: Apache-2.0
import { execFileSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { mkdtempSync, readFileSync } from "node:fs";
import * as https from "node:https";
import * as net from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { createClient, HttpsTransport, NamedPipeTransport, UnixSocketTransport } from "../src/node.js";
import {
  Client,
  type ClientOptions,
  contentSha256,
  DEFAULT_SEND_NOW_TIMEOUT_MS,
  type Transport,
  TransportError,
  type TransportSendOptions,
} from "../src/index.js";

type Wire = Record<string, any>;
const decode = (b: Uint8Array): Wire => JSON.parse(new TextDecoder().decode(b)) as Wire;

/** Records batches; the behaviour of each call is scripted. */
class Scripted implements Transport {
  batches: Uint8Array[][] = [];
  signals: (AbortSignal | undefined)[] = [];
  constructor(private readonly behave: (batch: Uint8Array[], options?: TransportSendOptions) => Promise<void> = () => Promise.resolve()) {}
  async send(batch: Uint8Array[], options?: TransportSendOptions): Promise<void> {
    this.signals.push(options?.signal);
    await this.behave(batch, options);
    this.batches.push([...batch]);
  }
  events(): Wire[] {
    return this.batches.flat().map(decode);
  }
}

const make = (transport: Transport, extra: Partial<ClientOptions> = {}): Client =>
  new Client({ agentId: "agent-7", agentName: "Agent 7", transport, flushIntervalMs: 5, backoffBaseMs: 1, backoffMaxMs: 5, ...extra });

const hang = (_batch: Uint8Array[], options?: TransportSendOptions): Promise<void> =>
  new Promise((_, reject) => {
    options?.signal?.addEventListener("abort", () => {
      reject(new Error("aborted by signal"));
    });
  });

describe("Client.sendNow", () => {
  it("sends one sanitized envelope, outside the queue, and resolves on acceptance", async () => {
    const t = new Scripted();
    const client = make(t);
    await expect(client.sendNow("mcp.call", { server: "s:local", tool: "t", call_id: "c1", args: { secret: 1 } })).resolves.toBeUndefined();
    expect(t.batches).toHaveLength(1);
    expect(t.batches[0]).toHaveLength(1);
    const [e] = t.events();
    expect(e).toMatchObject({ v: 1, type: "declared", kind: "mcp.call", agent: { id: "agent-7", name: "Agent 7" }, sdk: { name: "undenia-typescript" } });
    expect(e!.data).toEqual({ server: "s:local", tool: "t", call_id: "c1", args_sha256: contentSha256({ secret: 1 }) });
    expect(JSON.stringify(e)).not.toContain("secret");
    expect(t.signals[0]).toBeInstanceOf(AbortSignal);
    expect(client.stats).toMatchObject({ queued: 0, sent: 1, droppedAfterRetries: 0, rejected: 0 });
  });

  it("builds the same envelope as emit", async () => {
    const t = new Scripted();
    const client = make(t);
    client.emit("llm.request", { model: "m", prompt: "p", n: 1.5 });
    expect(await client.flush()).toBe(true);
    await client.sendNow("llm.request", { model: "m", prompt: "p", n: 1.5 });
    const [queued, direct] = t.events();
    const strip = (w: Wire): Wire => {
      const rest = { ...w };
      delete rest.id;
      delete rest.time;
      return rest;
    };
    expect(strip(direct!)).toEqual(strip(queued!));
    expect(direct!.id).not.toBe(queued!.id);
  });

  it("rejects on a refusal and makes a single attempt", async () => {
    let calls = 0;
    const client = make(
      new Scripted(() => {
        calls++;
        return Promise.reject(new TransportError("https: gateway answered 403", false));
      }),
    );
    const err = (await client.sendNow("mcp.call", {}).catch((e: unknown) => e)) as TransportError;
    expect(err).toBeInstanceOf(TransportError);
    expect(err.retryable).toBe(false);
    expect(err.message).toContain("403");
    expect(calls).toBe(1);
    expect(client.stats).toMatchObject({ sent: 0, droppedAfterRetries: 1, lastError: "https: gateway answered 403" });
  });

  it("does not retry a retryable failure", async () => {
    let calls = 0;
    const errors: string[] = [];
    const client = make(
      new Scripted(() => {
        calls++;
        return Promise.reject(new TransportError("https: gateway answered 503", true));
      }),
      {
        onError: (m) => {
          errors.push(m);
        },
      },
    );
    await expect(client.sendNow("mcp.call", {})).rejects.toMatchObject({ retryable: true });
    expect(calls).toBe(1);
    expect(errors).toEqual(["https: gateway answered 503"]);
  });

  it("wraps a non-transport failure without leaking its message", async () => {
    const client = make(new Scripted(() => Promise.reject(new SyntaxError("contains a secret"))));
    const err = (await client.sendNow("mcp.call", {}).catch((e: unknown) => e)) as TransportError;
    expect(err).toBeInstanceOf(TransportError);
    expect(err.message).toBe("sendNow: transport failed: SyntaxError");
    const odd = make(new Scripted(() => Promise.reject(Object.create(null) as Error)));
    await expect(odd.sendNow("mcp.call", {})).rejects.toThrow("sendNow: transport failed: Error");
  });

  it("rejects within the timeout and aborts the transport", async () => {
    const t = new Scripted(hang);
    const client = make(t);
    const started = performance.now();
    const err = (await client.sendNow("mcp.call", {}, { timeoutMs: 50 }).catch((e: unknown) => e)) as TransportError;
    const elapsed = performance.now() - started;
    expect(err).toBeInstanceOf(TransportError);
    expect(err.message).toBe("sendNow: not accepted within 50 ms");
    expect(elapsed).toBeLessThan(1000);
    expect(t.signals[0]!.aborted).toBe(true);
    expect(client.stats.droppedAfterRetries).toBe(1);
  });

  it("bounds a transport that ignores the signal", async () => {
    const client = make({ send: () => new Promise<void>(() => undefined) });
    await expect(client.sendNow("mcp.call", {}, { timeoutMs: 20 })).rejects.toThrow("not accepted within 20 ms");
    // An old-style transport without the options parameter still works.
    const legacy: Transport = { send: (batch: Uint8Array[]) => (batch.length ? Promise.resolve() : Promise.reject(new Error("empty"))) };
    await expect(make(legacy).sendNow("mcp.call", {})).resolves.toBeUndefined();
  });

  it("uses a 2 s default timeout", () => {
    expect(DEFAULT_SEND_NOW_TIMEOUT_MS).toBe(2000);
  });

  it("honours the caller's signal", async () => {
    const t = new Scripted(hang);
    const client = make(t);
    const early = new AbortController();
    early.abort();
    await expect(client.sendNow("mcp.call", {}, { signal: early.signal })).rejects.toThrow("sendNow: aborted by the caller");
    const late = new AbortController();
    const p = client.sendNow("mcp.call", {}, { signal: late.signal, timeoutMs: 5000 });
    setTimeout(() => {
      late.abort();
    }, 10);
    await expect(p).rejects.toThrow("sendNow: aborted by the caller");
    expect(t.signals.every((s) => s?.aborted)).toBe(true);
    // A signal that never fires is detached after success.
    const idle = new AbortController();
    await expect(make(new Scripted()).sendNow("x.y", {}, { signal: idle.signal })).resolves.toBeUndefined();
  });

  it("refuses when closed or too large, and on programming errors", async () => {
    const t = new Scripted();
    const client = make(t);
    await expect(client.sendNow("x.y", { blob: "y".repeat(60_000), more: Array(20).fill("z".repeat(60_000)) })).rejects.toMatchObject({
      message: "sendNow: the event is too large",
      retryable: false,
    });
    await expect(client.sendNow("", {})).rejects.toBeInstanceOf(RangeError);
    await expect(client.sendNow("x.y", { s: "\ud800" })).rejects.toBeInstanceOf(RangeError);
    await expect(client.sendNow("x.y", {}, { timeoutMs: 0 })).rejects.toBeInstanceOf(RangeError);
    await expect(client.sendNow("x.y", {}, { timeoutMs: Number.NaN })).rejects.toBeInstanceOf(RangeError);
    await client.close();
    await expect(client.sendNow("x.y", {})).rejects.toMatchObject({ message: "sendNow: the client is closed", retryable: false });
    expect(client.stats.rejected).toBe(2);
    expect(t.batches).toHaveLength(0);
  });

  it("does not wait for queued events, which are still delivered", async () => {
    const order: string[] = [];
    let release: (() => void) | undefined;
    const gate = new Promise<void>((r) => (release = r));
    const t = new Scripted(async (batch) => {
      const kinds = batch.map((b) => decode(b).kind as string);
      if (kinds.includes("queued.first")) await gate;
      order.push(...kinds);
    });
    const client = make(t, { flushIntervalMs: 1 });
    expect(client.emit("queued.first", {})).toBe(true);
    await new Promise((r) => setTimeout(r, 20)); // the queued batch is now in flight, held by the gate
    await client.sendNow("strict.now", {});
    expect(order).toEqual(["strict.now"]);
    release!();
    expect(await client.flush()).toBe(true);
    expect(order).toEqual(["strict.now", "queued.first"]);
    expect(client.stats).toMatchObject({ queued: 1, sent: 2 });
  });
});

describe("transports with sendNow", () => {
  it.skipIf(process.platform === "win32")("writes to a Unix socket and stops on abort", async () => {
    const dir = mkdtempSync(join(tmpdir(), "undenia-sn-"));
    const path = join(dir, "sdk.sock");
    const chunks: Buffer[] = [];
    const server = net.createServer((sock) => sock.on("data", (d: Buffer) => chunks.push(d)));
    await new Promise<void>((r) => server.listen(path, r));
    try {
      const client = createClient({ agentId: "a", endpoint: `unix://${path}` });
      await client.sendNow("mcp.call", { tool: "t" });
      await new Promise((r) => setTimeout(r, 30));
      expect(JSON.parse(Buffer.concat(chunks).toString().trim()) as Wire).toMatchObject({ kind: "mcp.call", data: { tool: "t" } });
      const transport = new UnixSocketTransport(path);
      const pre = new AbortController();
      pre.abort();
      await expect(transport.send([new Uint8Array([123, 125])], { signal: pre.signal })).rejects.toThrow("unix socket: aborted");
      const mid = new AbortController();
      const p = transport.send([new Uint8Array([123, 125])], { signal: mid.signal });
      mid.abort();
      await expect(p).rejects.toThrow("unix socket: aborted");
      // Nobody listening: rejected at once, not retried.
      const absent = createClient({ agentId: "a", endpoint: `unix://${join(dir, "absent.sock")}` });
      await expect(absent.sendNow("mcp.call", {})).rejects.toBeInstanceOf(TransportError);
      await expect(new NamedPipeTransport(join(dir, "absent"), 200).send([], { signal: pre.signal })).rejects.toThrow("named pipe: aborted");
    } finally {
      server.close();
    }
  });

  let openssl = true;
  try {
    execFileSync("openssl", ["version"], { stdio: "ignore" });
  } catch {
    openssl = false;
  }

  describe.skipIf(!openssl)("HTTPS", () => {
    let server: https.Server;
    let port = 0;
    let certPath = "";
    const statuses: (number | "hang")[] = [];
    const received: Wire[] = [];
    const token = randomBytes(16).toString("base64url");

    beforeAll(async () => {
      const dir = mkdtempSync(join(tmpdir(), "undenia-sn-tls-"));
      const keyPath = join(dir, "key.pem");
      certPath = join(dir, "cert.pem");
      execFileSync(
        "openssl",
        ["req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-keyout", keyPath, "-out", certPath, "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
        { stdio: "ignore" },
      );
      server = https.createServer({ key: readFileSync(keyPath), cert: readFileSync(certPath) }, (req, res) => {
        const parts: Buffer[] = [];
        req.on("data", (d: Buffer) => parts.push(d));
        req.on("end", () => {
          received.push(JSON.parse(Buffer.concat(parts).toString()) as Wire);
          const status = statuses.shift() ?? 202;
          if (status === "hang") return; // never answers
          res.statusCode = status;
          res.end();
        });
      });
      await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
      port = (server.address() as net.AddressInfo).port;
    });

    afterAll(() => {
      server.closeAllConnections();
      server.close();
    });

    const client = (opts: { ca?: boolean } = {}): Client =>
      make(new HttpsTransport(`https://localhost:${port}`, { token, timeoutMs: 5000, ...(opts.ca === false ? {} : { ca: readFileSync(certPath) }) }));

    it("resolves on 2xx only", async () => {
      const c = client();
      await c.sendNow("mcp.call", { tool: "t" });
      expect((received.at(-1)!.events as Wire[])[0]).toMatchObject({ kind: "mcp.call" });
      statuses.push(400);
      await expect(c.sendNow("mcp.call", {})).rejects.toMatchObject({ message: "https: gateway answered 400", retryable: false });
      statuses.push(503);
      await expect(c.sendNow("mcp.call", {})).rejects.toMatchObject({ message: "https: gateway answered 503", retryable: true });
      expect(c.stats).toMatchObject({ sent: 1, droppedAfterRetries: 2 });
    });

    it("rejects a gateway that does not answer within the timeout", async () => {
      statuses.push("hang");
      const c = client();
      const started = performance.now();
      await expect(c.sendNow("mcp.call", {}, { timeoutMs: 150 })).rejects.toThrow("not accepted within 150 ms");
      expect(performance.now() - started).toBeLessThan(2000);
    });

    it("rejects an untrusted certificate without leaking the token", async () => {
      const c = client({ ca: false });
      const err = (await c.sendNow("mcp.call", {}).catch((e: unknown) => e)) as TransportError;
      expect(err).toBeInstanceOf(TransportError);
      expect(err.message).not.toContain(token);
      expect(c.stats.droppedAfterRetries).toBe(1);
    });
  });
});
