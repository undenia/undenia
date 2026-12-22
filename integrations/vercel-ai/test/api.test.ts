// SPDX-License-Identifier: Apache-2.0
// Entry points: the Node.js helpers (shared recorder, default client to the
// sensor or gateway) and the edge entry (fetch transport).
import { mkdtempSync, rmSync } from "node:fs";
import { createServer, type Server } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { TransportError } from "@undenia/sdk";
import { afterEach, describe, expect, it, vi } from "vitest";

import * as edge from "../src/edge.js";
import * as node from "../src/index.js";
import { FetchTransport } from "../src/fetch-transport.js";
import { aiVersion, MemoryTransport, streamOf } from "./helpers.js";

const model = { provider: "test.chat", modelId: "m" };
const wrap = {
  doGenerate: () => Promise.resolve({ content: [], finishReason: "stop", usage: {} }),
  doStream: () => Promise.resolve({ stream: streamOf([]) }),
  params: { prompt: [] },
  model,
};

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("Node.js entry", () => {
  it("reads the installed AI SDK version for via.version", () => {
    expect(node.packageVersion("ai")).toBe(aiVersion());
    expect(node.packageVersion("no-such-package-undenia")).toBeUndefined();
  });

  it("createUndenia with a transport, and with client settings", async () => {
    const transport = new MemoryTransport();
    const undenia = node.createUndenia({ transport, clientOptions: { flushIntervalMs: 5, queueSize: 10 } });
    await undenia.middleware({ agentId: "a" }).wrapGenerate(wrap);
    await undenia.close();
    expect(transport.events.map((e) => e.kind)).toEqual(["llm.request", "llm.response"]);
    expect(transport.events[0]!.data.via).toEqual({ name: "ai-sdk", version: aiVersion() });
  });

  it("the default client sends to the local sensor socket", async () => {
    const dir = mkdtempSync(join(tmpdir(), "undenia-ai-sdk-"));
    const path = join(dir, "sdk.sock");
    const lines: string[] = [];
    const server: Server = createServer((sock) => {
      let buf = "";
      sock.on("data", (d: Buffer) => (buf += d.toString()));
      sock.on("end", () => lines.push(...buf.split("\n").filter(Boolean)));
    });
    await new Promise<void>((r) => server.listen(path, r));
    try {
      const undenia = node.createUndenia({ endpoint: `unix://${path}`, aiVersion: "7.0.0" });
      await undenia.middleware().wrapGenerate(wrap);
      expect(await undenia.close()).toBe(true);
      await new Promise((r) => setTimeout(r, 50));
      expect(lines.map((l) => JSON.parse(l).kind)).toEqual(["llm.request", "llm.response"]);
      expect(JSON.parse(lines[0]!).data.via.version).toBe("7.0.0");
    } finally {
      server.close();
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it("an invalid endpoint is counted, never thrown", async () => {
    const errors: string[] = [];
    const undenia = node.createUndenia({ endpoint: "ftp://nope", onError: (m) => errors.push(m) });
    expect(await undenia.middleware().wrapGenerate(wrap)).toMatchObject({ finishReason: "stop" });
    expect(errors).toEqual(["@undenia/ai-sdk: RangeError"]);
  });

  it("shared recorder helpers", async () => {
    vi.stubEnv("UNDENIA_ENDPOINT", "unix:///nonexistent/undenia.sock");
    expect(await node.flushUndenia()).toBe(true); // nothing created yet
    expect(await node.closeUndenia()).toBe(true);
    const mw = node.undeniaMiddleware({ agentId: "x" });
    expect(node.sharedUndenia()).toBe(node.sharedUndenia());
    expect(await mw.wrapGenerate(wrap)).toMatchObject({ finishReason: "stop" });
    const tools = node.withUndenia({ t: { execute: () => 1 } });
    expect(tools.t.execute()).toBe(1);
    const own = node.createUndenia({ transport: new MemoryTransport() });
    expect(node.withUndenia({ t: { execute: () => 2 } }, { undenia: own }).t.execute()).toBe(2);
    expect(node.undeniaMiddleware({ undenia: own }).specificationVersion).toBe("v4");
    await node.flushUndenia(100);
    await node.closeUndenia(100);
    expect(node.sharedUndenia().stats.droppedAfterRetries + node.sharedUndenia().stats.queued).toBeGreaterThan(0);
  });

  it("VERSION matches package.json", async () => {
    const pkg = (await import("../package.json", { with: { type: "json" } })).default as { version: string };
    expect(node.VERSION).toBe(pkg.version);
    expect(edge.VERSION).toBe(pkg.version);
  });
});

function fakeFetch(answer: (url: string, init: RequestInit) => Promise<Response> | Response) {
  const calls: { url: string; init: RequestInit }[] = [];
  const fn = (async (url: string, init: RequestInit) => {
    calls.push({ url, init });
    return answer(url, init);
  }) as unknown as typeof fetch;
  return { fn, calls };
}

describe("FetchTransport", () => {
  it("validates the endpoint", () => {
    const f = fakeFetch(() => new Response(null, { status: 202 })).fn;
    expect(() => new FetchTransport("http://gw.example", { fetch: f })).toThrow(RangeError);
    expect(() => new FetchTransport("not a url", { fetch: f })).toThrow(RangeError);
    expect(() => new FetchTransport("https://u:p@gw.example", { fetch: f })).toThrow(/credentials/);
    expect(() => new FetchTransport("https://gw.example/?a=1", { fetch: f })).toThrow(/query/);
    expect(new FetchTransport("https://gw.example/base/", { fetch: f }).url).toBe("https://gw.example/base/v1/declared");
  });

  it("posts the batch with the token and refuses redirects", async () => {
    const { fn, calls } = fakeFetch(() => new Response("ok", { status: 202 }));
    const t = new FetchTransport("https://gw.example", { token: "tok-1", fetch: fn });
    await t.send([new TextEncoder().encode('{"a":1}'), new TextEncoder().encode('{"b":2}')]);
    expect(calls[0]!.url).toBe("https://gw.example/v1/declared");
    expect(calls[0]!.init.body).toBe('{"events":[{"a":1},{"b":2}]}');
    expect(calls[0]!.init.redirect).toBe("manual");
    expect((calls[0]!.init.headers as Record<string, string>).Authorization).toBe("Bearer tok-1");
    await new FetchTransport("https://gw.example", { fetch: fn }).send([]);
    expect((calls[1]!.init.headers as Record<string, string>).Authorization).toBeUndefined();
  });

  it("maps answers and failures to retryable or final transport errors, without the token", async () => {
    const send = (fn: typeof fetch, timeoutMs?: number) =>
      new FetchTransport("https://gw.example", { token: "tok-secret", fetch: fn, ...(timeoutMs ? { timeoutMs } : {}) }).send([]);
    for (const [status, retryable] of [
      [500, true],
      [429, true],
      [401, false],
      [302, false],
    ] as const) {
      const err = await send(fakeFetch(() => new Response(null, { status })).fn).catch((e: unknown) => e);
      expect(err).toBeInstanceOf(TransportError);
      expect((err as TransportError).retryable).toBe(retryable);
      expect((err as Error).message).toBe(`fetch: gateway answered ${status}`);
    }
    const net = await send(fakeFetch(() => Promise.reject(new TypeError("fetch failed tok-secret"))).fn).catch((e: unknown) => e);
    expect((net as Error).message).toBe("fetch: TypeError");
    // eslint-disable-next-line @typescript-eslint/prefer-promise-reject-errors -- a fetch that rejects with a non-Error
    const odd = await send(fakeFetch(() => Promise.reject("x")).fn).catch((e: unknown) => e);
    expect((odd as Error).message).toBe("fetch: error");
    const hang = fakeFetch(
      (_u, init) =>
        new Promise((_, reject) => {
          init.signal!.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        }),
    ).fn;
    const timeout = await send(hang, 20).catch((e: unknown) => e);
    expect((timeout as TransportError).message).toBe("fetch: timeout");
    expect((timeout as TransportError).retryable).toBe(true);
  });

  it("needs a fetch implementation", () => {
    vi.stubGlobal("fetch", undefined);
    try {
      expect(() => new FetchTransport("https://gw.example")).toThrow(TypeError);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("edge entry", () => {
  it("sends to the gateway named by the environment, with fetch", async () => {
    const { fn, calls } = fakeFetch(() => new Response(null, { status: 202 }));
    vi.stubGlobal("fetch", fn);
    vi.stubEnv("UNDENIA_ENDPOINT", "https://gw.example");
    vi.stubEnv("UNDENIA_TOKEN", "tok-env");
    vi.stubEnv("UNDENIA_AI_SDK_VERSION", "7.1.18");
    try {
      const undenia = edge.createUndenia({ clientOptions: { flushIntervalMs: 5, timeoutMs: 1000 } });
      await undenia.middleware().wrapGenerate(wrap);
      expect(await undenia.flush()).toBe(true);
      expect(calls).toHaveLength(1);
      expect((calls[0]!.init.headers as Record<string, string>).Authorization).toBe("Bearer tok-env");
      const events = JSON.parse(calls[0]!.init.body as string).events;
      expect(events.map((e: { kind: string }) => e.kind)).toEqual(["llm.request", "llm.response"]);
      expect(events[0].data.via).toEqual({ name: "ai-sdk", version: "7.1.18" });
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("explicit options and a custom transport", async () => {
    const transport = new MemoryTransport();
    const undenia = edge.createUndenia({ transport, aiVersion: "6.0.0" });
    await undenia.middleware().wrapGenerate(wrap);
    await undenia.close();
    expect(transport.events[0]!.data.via.version).toBe("6.0.0");
    const { fn, calls } = fakeFetch(() => new Response(null, { status: 202 }));
    vi.stubGlobal("fetch", fn);
    try {
      const u2 = edge.createUndenia({ endpoint: "https://gw2.example", token: "tok-opt", onError: () => undefined });
      await u2.middleware().wrapGenerate(wrap);
      await u2.close();
      expect(calls[0]!.url).toBe("https://gw2.example/v1/declared");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("without an endpoint, errors are counted and the model call goes on", async () => {
    vi.stubEnv("UNDENIA_ENDPOINT", "");
    const errors: string[] = [];
    const undenia = edge.createUndenia({ onError: (m) => errors.push(m) });
    expect(await undenia.middleware().wrapGenerate(wrap)).toMatchObject({ finishReason: "stop" });
    expect(errors).toEqual(["@undenia/ai-sdk: RangeError"]);
  });

  it("envVar tolerates runtimes without process.env", () => {
    expect(edge.envVar("NO_SUCH_VAR_UNDENIA")).toBeUndefined();
    vi.stubGlobal("process", undefined);
    try {
      expect(edge.envVar("PATH")).toBeUndefined();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("shared helpers", async () => {
    vi.stubEnv("UNDENIA_ENDPOINT", "");
    expect(await edge.flushUndenia()).toBe(true);
    expect(await edge.closeUndenia()).toBe(true);
    expect(edge.withUndenia({ t: { execute: () => 3 } }).t.execute()).toBe(3);
    expect(await edge.undeniaMiddleware().wrapGenerate(wrap)).toMatchObject({ finishReason: "stop" });
    expect(edge.sharedUndenia().stats.errors).toBeGreaterThan(0);
    expect(await edge.flushUndenia()).toBe(true);
    expect(await edge.closeUndenia()).toBe(true);
  });
});
