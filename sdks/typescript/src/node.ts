// SPDX-License-Identifier: Apache-2.0
/**
 * Node.js entry point: transports to the local sensor (Unix socket, Windows
 * named pipe) and to the gateway (HTTPS, TLS 1.3 minimum, optional mTLS),
 * plus file verification.
 * @module
 */
import { createReadStream, readFileSync, statSync } from "node:fs";
import * as https from "node:https";
import * as net from "node:net";
import { platform } from "node:process";

import { Client, type ClientOptions, SDK_NAME, type Transport, TransportError, type TransportSendOptions } from "./client.js";
import { type KeyValidity, type LineItem, loadTrustedKeys, MAX_LINE_BYTES, Report, verifyItems, type VerifyOptions } from "./verify.js";
import { VERSION } from "./version.js";

export * from "./index.js";

/** Default endpoint of the local sensor for this platform. */
export const DEFAULT_ENDPOINT =
  platform === "win32"
    ? "pipe://undenia-sdk"
    : platform === "darwin"
      ? "unix:///var/run/undenia/sdk.sock"
      : "unix:///run/undenia/sdk.sock";

function frame(batch: Uint8Array[]): Buffer {
  return Buffer.concat(batch.flatMap((b) => [Buffer.from(b), Buffer.from("\n")]));
}

function streamSend(connect: () => net.Socket, payload: Buffer, timeoutMs: number, label: string, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new TransportError(`${label}: aborted`, true));
      return;
    }
    const socket = connect();
    let settled = false;
    const onAbort = (): void => {
      done(new Error("aborted"));
    };
    const done = (err?: Error): void => {
      if (settled) return;
      settled = true;
      signal?.removeEventListener("abort", onAbort);
      socket.destroy();
      if (err) reject(new TransportError(`${label}: ${(err as NodeJS.ErrnoException).code ?? err.message}`, true));
      else resolve();
    };
    socket.setTimeout(timeoutMs, () => {
      done(new Error("timeout"));
    });
    signal?.addEventListener("abort", onAbort, { once: true });
    socket.once("error", done);
    socket.once("connect", () => {
      socket.end(payload, () => {
        done();
      });
    });
  });
}

/** Newline-delimited JSON over a Unix domain socket (Linux, macOS). */
export class UnixSocketTransport implements Transport {
  constructor(
    readonly path: string,
    readonly timeoutMs = 2000,
  ) {}

  send(batch: Uint8Array[], options: TransportSendOptions = {}): Promise<void> {
    return streamSend(() => net.createConnection({ path: this.path }), frame(batch), this.timeoutMs, "unix socket", options.signal);
  }
}

/** Newline-delimited JSON over a Windows named pipe (`\\.\pipe\<name>`). */
export class NamedPipeTransport implements Transport {
  readonly path: string;
  constructor(
    name: string,
    readonly timeoutMs = 2000,
  ) {
    this.path = name.startsWith("\\\\") ? name : `\\\\.\\pipe\\${name}`;
  }

  send(batch: Uint8Array[], options: TransportSendOptions = {}): Promise<void> {
    return streamSend(() => net.createConnection({ path: this.path }), frame(batch), this.timeoutMs, "named pipe", options.signal);
  }
}

/** Options of {@link HttpsTransport}. */
export interface HttpsTransportOptions {
  token?: string | undefined;
  timeoutMs?: number;
  /** PEM CA bundle; defaults to `UNDENIA_CA_FILE` or the system roots. */
  ca?: string | Buffer;
  /** PEM client certificate and key for mTLS; default `UNDENIA_CLIENT_CERT` / `UNDENIA_CLIENT_KEY`. */
  cert?: string | Buffer;
  key?: string | Buffer;
}

/**
 * HTTPS to the gateway: POST `{"events":[...]}` to `<endpoint>/v1/declared`.
 * TLS 1.3 minimum, redirects not followed, the token never appears in errors.
 */
export class HttpsTransport implements Transport {
  readonly host: string;
  readonly port: number;
  readonly path: string;
  private readonly token: string | undefined;
  private readonly timeoutMs: number;
  private readonly tls: https.RequestOptions;

  constructor(url: string, options: HttpsTransportOptions = {}) {
    const parsed = new URL(url);
    if (parsed.protocol !== "https:" || !parsed.hostname) throw new RangeError("the gateway endpoint must be an https:// URL");
    if (parsed.username || parsed.password) throw new RangeError("credentials must not be embedded in the endpoint URL");
    this.host = parsed.hostname.replace(/^\[|\]$/g, "");
    this.port = parsed.port ? Number(parsed.port) : 443;
    this.path = parsed.pathname.replace(/\/+$/, "") + "/v1/declared";
    this.token = options.token;
    this.timeoutMs = options.timeoutMs ?? 5000;
    const env = process.env;
    const ca = options.ca ?? (env.UNDENIA_CA_FILE ? readFileSync(env.UNDENIA_CA_FILE) : undefined);
    const cert = options.cert ?? (env.UNDENIA_CLIENT_CERT ? readFileSync(env.UNDENIA_CLIENT_CERT) : undefined);
    const key = options.key ?? (env.UNDENIA_CLIENT_KEY ? readFileSync(env.UNDENIA_CLIENT_KEY) : undefined);
    this.tls = { minVersion: "TLSv1.3", ...(ca ? { ca } : {}), ...(cert ? { cert } : {}), ...(key ? { key } : {}) };
  }

  send(batch: Uint8Array[], options: TransportSendOptions = {}): Promise<void> {
    const body = Buffer.concat([
      Buffer.from('{"events":['),
      ...batch.flatMap((b, i) => (i ? [Buffer.from(","), Buffer.from(b)] : [Buffer.from(b)])),
      Buffer.from("]}"),
    ]);
    const headers: Record<string, string | number> = {
      "Content-Type": "application/json",
      "Content-Length": body.length,
      "User-Agent": `${SDK_NAME}/${VERSION}`,
    };
    if (this.token) headers.Authorization = `Bearer ${this.token}`;
    return new Promise((resolve, reject) => {
      const req = https.request(
        { ...this.tls, host: this.host, port: this.port, path: this.path, method: "POST", headers, timeout: this.timeoutMs, agent: false, ...(options.signal ? { signal: options.signal } : {}) },
        (res) => {
          let seen = 0;
          res.on("data", (chunk: Buffer) => {
            seen += chunk.length;
            if (seen > 4096) res.destroy();
          });
          res.on("error", () => undefined);
          res.on("close", () => {
            const status = res.statusCode ?? 0;
            if (status >= 200 && status < 300) resolve();
            else reject(new TransportError(`https: gateway answered ${status}`, [408, 425, 429].includes(status) || status >= 500));
          });
          res.resume();
        },
      );
      req.on("timeout", () => {
        req.destroy(new Error("timeout"));
      });
      req.on("error", (err: NodeJS.ErrnoException) => {
        reject(new TransportError(`https: ${err.code ?? err.name}`, true));
      });
      req.end(body);
    });
  }
}

/** Build a transport from `unix://PATH`, `pipe://NAME` or `https://HOST[:PORT]`. */
export function transportFromEndpoint(endpoint: string, options: HttpsTransportOptions = {}): Transport {
  if (endpoint.startsWith("unix://")) return new UnixSocketTransport(endpoint.slice(7), options.timeoutMs);
  if (endpoint.startsWith("pipe://")) return new NamedPipeTransport(endpoint.slice(7), options.timeoutMs);
  if (endpoint.startsWith("\\\\.\\pipe\\")) return new NamedPipeTransport(endpoint, options.timeoutMs);
  if (endpoint.startsWith("https://")) return new HttpsTransport(endpoint, options);
  throw new RangeError("endpoint must start with unix://, pipe:// or https://");
}

/**
 * Create a client for this machine. The endpoint defaults to
 * `UNDENIA_ENDPOINT`, then to the local sensor; the gateway token to `UNDENIA_TOKEN`.
 */
export function createClient(
  options: Omit<ClientOptions, "transport"> & { endpoint?: string; token?: string; timeoutMs?: number; transport?: Transport },
): Client {
  const { endpoint, token, timeoutMs, transport, ...rest } = options;
  const chosen =
    transport ??
    transportFromEndpoint(endpoint ?? process.env.UNDENIA_ENDPOINT ?? DEFAULT_ENDPOINT, {
      token: token ?? process.env.UNDENIA_TOKEN,
      ...(timeoutMs !== undefined ? { timeoutMs } : {}),
    });
  return new Client({ ...rest, transport: chosen });
}

/**
 * Read a file line by line like the reference reader: `\n` ends a line, one
 * trailing `\r` is removed, and a line over `maxLineBytes` is yielded as its
 * length without being kept in memory.
 */
export async function* readLines(path: string, maxLineBytes = MAX_LINE_BYTES): AsyncGenerator<LineItem> {
  let parts: Buffer[] = [];
  let kept = 0;
  let seen = 0;
  let any = false;
  const finish = (): LineItem => {
    let line = Buffer.concat(parts);
    if (line.length && line[line.length - 1] === 0x0d && seen <= maxLineBytes + 1) {
      line = line.subarray(0, line.length - 1);
      seen--;
    }
    return seen > maxLineBytes ? seen : new Uint8Array(line);
  };
  for await (const chunk of createReadStream(path) as AsyncIterable<Buffer>) {
    let start = 0;
    while (start <= chunk.length) {
      const nl = chunk.indexOf(0x0a, start);
      const piece = chunk.subarray(start, nl < 0 ? chunk.length : nl);
      if (piece.length || nl >= 0) any = true;
      if (seen <= maxLineBytes) {
        const room = Math.max(maxLineBytes + 1 - kept, 0);
        const take = piece.subarray(0, room);
        parts.push(take);
        kept += take.length;
      }
      seen += piece.length;
      if (nl < 0) break;
      yield finish();
      parts = [];
      kept = 0;
      seen = 0;
      any = false;
      start = nl + 1;
    }
  }
  if (any) yield finish();
}

/** Verify an export file; an unreadable file gives a report with status `ERROR`. */
export async function verifyFile(path: string, options: VerifyOptions = {}): Promise<Report> {
  try {
    if (statSync(path).isDirectory()) return Report.inputError(`${path} is a directory`);
  } catch (e) {
    return Report.inputError(`cannot open ${path}: ${(e as NodeJS.ErrnoException).code ?? "error"}`);
  }
  return verifyItems(readLines(path, options.maxLineBytes), options);
}

/** Read and parse a keys file (`{"sensors": {...}}`). Throws `RangeError` or a file system error. */
export function readTrustedKeys(path: string): Record<string, (string | KeyValidity)[]> {
  const data = readFileSync(path);
  return loadTrustedKeys(data);
}
