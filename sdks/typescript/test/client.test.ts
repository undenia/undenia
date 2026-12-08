// SPDX-License-Identifier: Apache-2.0
import { execFileSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { mkdtempSync, readFileSync } from "node:fs";
import * as https from "node:https";
import * as net from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { afterEach, describe, expect, it } from "vitest";

import {
  createClient,
  DEFAULT_ENDPOINT,
  HttpsTransport,
  NamedPipeTransport,
  transportFromEndpoint,
  UnixSocketTransport,
} from "../src/node.js";
import {
  canonicalize,
  Client,
  type ClientOptions,
  contentSha256,
  sanitizeData,
  sha256B64url,
  traceLlm,
  traceTool,
  type Transport,
  TransportError,
} from "../src/index.js";

class Recorder implements Transport {
  batches: Uint8Array[][] = [];
  calls = 0;
  constructor(
    public failures = 0,
    readonly retryable = true,
    readonly delayMs = 0,
  ) {}
  async send(batch: Uint8Array[]): Promise<void> {
    this.calls++;
    if (this.delayMs) await new Promise((r) => setTimeout(r, this.delayMs));
    if (this.failures > 0) {
      this.failures--;
      throw new TransportError("boom", this.retryable);
    }
    this.batches.push([...batch]);
  }
  events(): Record<string, any>[] {
    return this.batches.flat().map((b) => JSON.parse(new TextDecoder().decode(b)) as Record<string, any>);
  }
  wire(): string {
    return this.batches.flat().map((b) => new TextDecoder().decode(b)).join("\n");
  }
}

const make = (transport: Transport, extra: Partial<ClientOptions> = {}): Client =>
  new Client({ agentId: "agent-7", agentName: "Agent 7", transport, flushIntervalMs: 5, backoffBaseMs: 1, backoffMaxMs: 5, ...extra });

describe("sanitizeData", () => {
  it("hashes sensitive members and normalises numbers", () => {
    const clean = sanitizeData({
      prompt: "my secret prompt",
      Messages: [{ role: "user", content: "hi" }],
      nested: { body: new TextEncoder().encode("raw"), fine: 1 },
      ratio: 0.5,
      big: 2 ** 60,
      bigint: 10n,
      hugeBigint: 2n ** 70n,
      list: [1.25, "x", null, true, new Uint8Array([1])],
    });
    expect(clean.prompt_sha256).toBe(sha256B64url("my secret prompt"));
    expect(clean.Messages_sha256).toBe(sha256B64url(canonicalize([{ role: "user", content: "hi" }])));
    expect(clean.nested).toEqual({ body_sha256: sha256B64url(new TextEncoder().encode("raw")), fine: 1 });
    expect(clean.ratio).toBe("0.5");
    // A JS number above 2^53 is a double: it is written like RFC 8785 numbers.
    // Exact big integers must be passed as bigint (the Python SDK's int).
    expect(clean.big).toBe("1152921504606847000");
    expect(clean.bigint).toBe(10);
    expect(clean.hugeBigint).toBe((2n ** 70n).toString());
    expect(clean.list).toEqual(["1.25", "x", null, true, sha256B64url(new Uint8Array([1]))]);
    expect(JSON.stringify(clean)).not.toMatch(/secret|"hi"/);
  });

  it("truncates and rejects", () => {
    const clean = sanitizeData({ path: "x".repeat(70_000) });
    expect(clean.truncated).toBe(true);
    expect((clean.path as string).length).toBe(64 * 1024);
    expect(() => sanitizeData({ when: new Date() })).toThrow(TypeError);
    expect(() => sanitizeData({ u: undefined })).toThrow(TypeError);
    let deep: Record<string, unknown> = {};
    for (let i = 0; i < 40; i++) deep = { a: deep };
    expect(() => sanitizeData(deep)).toThrow(RangeError);
  });

  it("hashes content", () => {
    expect(contentSha256("abc")).toBe(sha256B64url("abc"));
    expect(contentSha256({ b: 1, a: [0.5] })).toBe(sha256B64url('{"a":["0.5"],"b":1}'));
  });
});

describe("Client", () => {
  it("emits SPEC.md §6 events without content", async () => {
    const rec = new Recorder();
    const client = make(rec);
    client.llmRequest({ provider: "anthropic", model: "m1", requestId: "r1", body: '{"prompt":"x"}', tokensIn: 3 });
    client.llmResponse({ provider: "anthropic", model: "m1", requestId: "r1", body: "answer", tokensOut: 5 });
    client.mcpCall({ server: "fs", tool: "read", callId: "c1", args: { path: "/etc/passwd" } });
    client.mcpResult({ server: "fs", tool: "read", callId: "c1", args: {}, result: "root:x:0:0" });
    client.approvalRequested({ requestId: "a1", action: "deploy" });
    client.approvalDecided({ requestId: "a1", action: "deploy", approver: "alice", decision: "yes" });
    client.emit("custom.kind", { prompt: "hidden" });
    expect(await client.close()).toBe(true);
    const events = rec.events();
    expect(events.map((e) => e.kind)).toEqual([
      "llm.request",
      "llm.response",
      "mcp.call",
      "mcp.result",
      "approval.requested",
      "approval.decided",
      "custom.kind",
    ]);
    for (const e of events) {
      expect(e.type).toBe("declared");
      expect(e.agent).toEqual({ id: "agent-7", name: "Agent 7" });
      expect(e.sdk.name).toBe("undenia-typescript");
    }
    expect(events[0]!.data.body_sha256).toBe(sha256B64url('{"prompt":"x"}'));
    expect(events[2]!.data.args_sha256).toBe(contentSha256({ path: "/etc/passwd" }));
    expect(events[4]!.data.decision).toBe("pending");
    expect(events[6]!.data).toEqual({ prompt_sha256: sha256B64url("hidden") });
    expect(rec.wire()).not.toMatch(/etc\/passwd|root:x|hidden|answer/);
    expect(client.stats.sent).toBe(7);
    expect(client.emit("x.y", {})).toBe(false);
    expect(client.stats.rejected).toBe(1);
  });

  it("retries with a bound", async () => {
    const errors: string[] = [];
    const ok = new Recorder(2);
    const c1 = make(ok, { onError: (m) => errors.push(m) });
    c1.emit("x.y", {});
    await c1.flush();
    expect([c1.stats.sent, ok.calls]).toEqual([1, 3]);
    expect(errors).toEqual(["boom", "boom"]);
    const bad = new Recorder(100);
    const c2 = make(bad, { maxRetries: 3 });
    c2.emit("x.y", {});
    await c2.flush();
    expect([c2.stats.droppedAfterRetries, bad.calls]).toEqual([1, 4]);
    const fatal = new Recorder(1, false);
    const c3 = make(fatal);
    c3.emit("x.y", {});
    await c3.flush();
    expect([c3.stats.droppedAfterRetries, fatal.calls]).toEqual([1, 1]);
    const broken: Transport = {
      send: () => Promise.reject(new Error("bug")),
    };
    const c4 = make(broken, {
      maxRetries: 1,
      onError: () => {
        throw new Error("callback bug");
      },
    });
    c4.emit("x.y", {});
    await c4.flush();
    expect(c4.stats.lastError).toBe("transport failed: Error");
  });

  it("bounds the queue and batches", async () => {
    const slow = new Recorder(0, true, 100);
    const client = make(slow, { queueSize: 3, batchSize: 1 });
    const results = Array.from({ length: 10 }, (_, i) => client.emit("x.y", { i }));
    expect(results.filter((r) => !r).length).toBeGreaterThanOrEqual(6);
    expect(await client.flush(0)).toBe(false);
    await client.flush(10_000);
    expect(client.stats.droppedQueueFull).toBe(results.filter((r) => !r).length);
    const rec = new Recorder();
    const batching = make(rec, { batchSize: 4, flushIntervalMs: 10_000 });
    for (let i = 0; i < 8; i++) batching.emit("x.y", { i });
    await batching.flush();
    expect(rec.batches.map((b) => b.length)).toEqual([4, 4]);
    expect(make(rec).emit("x.y", { items: Array(20).fill("y".repeat(60_000)) })).toBe(false);
  });

  it("validates options", () => {
    const rec = new Recorder();
    expect(() => new Client({ agentId: "", transport: rec })).toThrow(RangeError);
    expect(() => new Client({ agentId: "a", transport: rec, queueSize: 0 })).toThrow(RangeError);
    expect(() => new Client({ agentId: "a", transport: rec, maxRetries: -1 })).toThrow(RangeError);
    expect(() => make(rec).emit("", {})).toThrow(RangeError);
    expect(() => make(rec).emit("x", { s: "\ud800" })).toThrow(RangeError);
  });
});

describe("transports", () => {
  const env = { ...process.env };
  afterEach(() => {
    process.env = { ...env };
  });

  it("parses endpoints", () => {
    expect(transportFromEndpoint("unix:///run/x.sock")).toBeInstanceOf(UnixSocketTransport);
    const pipe = transportFromEndpoint("pipe://undenia-sdk") as NamedPipeTransport;
    expect(pipe.path).toBe("\\\\.\\pipe\\undenia-sdk");
    expect(transportFromEndpoint("\\\\.\\pipe\\x")).toBeInstanceOf(NamedPipeTransport);
    const h = transportFromEndpoint("https://gw.example:8443/base/") as HttpsTransport;
    expect([h.host, h.port, h.path]).toEqual(["gw.example", 8443, "/base/v1/declared"]);
    expect(() => transportFromEndpoint("http://gw.example")).toThrow(RangeError);
    expect(() => new HttpsTransport("http://gw.example")).toThrow(RangeError);
    expect(() => new HttpsTransport("https://u:p@gw.example")).toThrow(RangeError);
    expect(DEFAULT_ENDPOINT).toMatch(/^(unix|pipe):\/\//);
    process.env.UNDENIA_ENDPOINT = "unix:///tmp/undenia-test.sock";
    expect(createClient({ agentId: "a" })).toBeInstanceOf(Client);
  });

  it.skipIf(process.platform === "win32")("sends over a Unix socket", async () => {
    const dir = mkdtempSync(join(tmpdir(), "undenia-"));
    const path = join(dir, "sdk.sock");
    const chunks: Buffer[] = [];
    const server = net.createServer((sock) => sock.on("data", (d: Buffer) => chunks.push(d)));
    await new Promise<void>((r) => server.listen(path, r));
    const client = createClient({ agentId: "a", endpoint: `unix://${path}`, flushIntervalMs: 5 });
    client.emit("x.y", { n: 1 });
    client.emit("x.z", { n: 2 });
    expect(await client.close()).toBe(true);
    await new Promise((r) => setTimeout(r, 50));
    server.close();
    const text = Buffer.concat(chunks).toString();
    expect(text.endsWith("\n")).toBe(true);
    expect(text.trim().split("\n").map((l) => (JSON.parse(l) as { kind: string }).kind)).toEqual(["x.y", "x.z"]);
    await expect(new UnixSocketTransport(join(dir, "absent.sock"), 200).send([new Uint8Array([123, 125])])).rejects.toMatchObject({
      retryable: true,
    });
    await expect(new NamedPipeTransport(join(dir, "absent-pipe"), 200).send([])).rejects.toBeInstanceOf(TransportError);
  });

  let openssl = true;
  try {
    execFileSync("openssl", ["version"], { stdio: "ignore" });
  } catch {
    openssl = false;
  }

  it.skipIf(!openssl)("posts over HTTPS with TLS 1.3 and a bearer token", async () => {
    const dir = mkdtempSync(join(tmpdir(), "undenia-tls-"));
    const keyPath = join(dir, "key.pem");
    const certPath = join(dir, "cert.pem");
    execFileSync(
      "openssl",
      ["req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-keyout", keyPath, "-out", certPath, "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
      { stdio: "ignore" },
    );
    const received: { auth: string | undefined; path: string | undefined; body: { events: { kind: string }[] } }[] = [];
    const statuses = [503];
    const server = https.createServer({ key: readFileSync(keyPath), cert: readFileSync(certPath) }, (req, res) => {
      const parts: Buffer[] = [];
      req.on("data", (d: Buffer) => parts.push(d));
      req.on("end", () => {
        received.push({ auth: req.headers.authorization, path: req.url, body: JSON.parse(Buffer.concat(parts).toString()) as { events: { kind: string }[] } });
        res.statusCode = statuses.shift() ?? 202;
        res.end();
      });
    });
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    const port = (server.address() as net.AddressInfo).port;
    const token = randomBytes(16).toString("base64url");
    try {
      const transport = new HttpsTransport(`https://localhost:${port}`, { token, ca: readFileSync(certPath) });
      const client = make(transport);
      client.emit("x.y", { n: 1 });
      expect(await client.flush(10_000)).toBe(true);
      expect(client.stats.sent).toBe(1);
      expect(received).toHaveLength(2);
      expect(received[1]!.auth).toBe(`Bearer ${token}`);
      expect(received[1]!.path).toBe("/v1/declared");
      expect(received[1]!.body.events[0]!.kind).toBe("x.y");
      statuses.push(400);
      await expect(transport.send([new Uint8Array([123, 125])])).rejects.toMatchObject({ retryable: false });
      // Untrusted certificate: retryable, and the token never appears in the error.
      const untrusted = new HttpsTransport(`https://localhost:${port}`, { token, timeoutMs: 2000 });
      const err = (await untrusted.send([new Uint8Array([123, 125])]).catch((e: unknown) => e)) as TransportError;
      expect(err).toBeInstanceOf(TransportError);
      expect(err.retryable).toBe(true);
      expect(err.message).not.toContain(token);
      process.env.UNDENIA_CA_FILE = certPath;
      await new HttpsTransport(`https://localhost:${port}`).send([new Uint8Array([123, 125])]);
      expect(received.at(-1)!.auth).toBeUndefined();
    } finally {
      server.close();
    }
  });
});

describe("integrations", () => {
  it("traces LLM calls", async () => {
    const rec = new Recorder();
    const client = make(rec);
    const out = await traceLlm(client, { provider: "openai", model: "m", request: { messages: ["hi"] } }, (call) => {
      call.setResponse("hello", { tokensIn: 4, tokensOut: 2 });
      return 42;
    });
    expect(out).toBe(42);
    await expect(
      traceLlm(client, { provider: "openai", model: "m", request: "x" }, async () => {
        throw new SyntaxError("user data");
      }),
    ).rejects.toThrow("user data");
    await client.flush();
    const ev = rec.events();
    expect(ev.map((e) => e.kind)).toEqual(["llm.request", "llm.response", "llm.request", "llm.response"]);
    expect(ev[0]!.data.request_id).toBe(ev[1]!.data.request_id);
    expect(ev[1]!.data.body_sha256).toBe(sha256B64url("hello"));
    expect(ev[1]!.data.tokens_out).toBe(2);
    expect(ev[3]!.data.error).toBe("SyntaxError");
    expect(rec.wire()).not.toContain("user data");
  });

  it("traces tools (sync and async)", async () => {
    const rec = new Recorder();
    const client = make(rec);
    const read = traceTool(client, { server: "fs" }, function readFile(args: { path: string }) {
      return `content of ${args.path}`;
    });
    const fail = traceTool(client, { server: "fs", tool: "fail" }, () => {
      throw new RangeError("secret detail");
    });
    const fetchIt = traceTool(client, { server: "web" }, async (url: string, n: number) => ({ status: 200, url, n, when: new Date(0) }));
    const broken = traceTool(client, { server: "web", tool: "broken" }, async () => {
      throw new Error("nope");
    });
    expect(read({ path: "/a" })).toBe("content of /a");
    expect(() => fail()).toThrow("secret detail");
    expect((await fetchIt("https://x", 2)).status).toBe(200);
    await expect(broken()).rejects.toThrow("nope");
    await client.flush();
    const ev = rec.events();
    expect(ev.map((e) => [e.kind, e.data.tool])).toEqual([
      ["mcp.call", "readFile"],
      ["mcp.result", "readFile"],
      ["mcp.call", "fail"],
      ["mcp.result", "fail"],
      ["mcp.call", "anonymous"],
      ["mcp.result", "anonymous"],
      ["mcp.call", "broken"],
      ["mcp.result", "broken"],
    ]);
    expect(ev[0]!.data.args_sha256).toBe(contentSha256({ path: "/a" }));
    expect(ev[1]!.data.result_sha256).toBe(sha256B64url("content of /a"));
    expect(ev[4]!.data.args_sha256).toBe(contentSha256(["https://x", 2]));
    expect(ev[3]!.data.error).toBe("RangeError");
    expect(rec.wire()).not.toMatch(/secret detail|content of/);
  });

  it("never breaks the traced function", async () => {
    const client = make(new Recorder());
    await client.close();
    const add = traceTool(client, { server: "s" }, (a: number, b: number) => a + b);
    expect(add(1, 2)).toBe(3);
    const weird = traceTool(client, { server: "s" }, (...xs: unknown[]) => xs.length);
    expect(weird(1, new Map(), [Symbol("s")], undefined)).toBe(4);
  });
});
