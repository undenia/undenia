// SPDX-License-Identifier: Apache-2.0
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

import { type Transport, TransportError } from "@undenia/sdk/node";

import { type ConnectorHandle, type ConnectorOptions, registerConnector } from "../src/plugin.js";
import type { HookName, HookOptions, PluginApi } from "../src/types.js";

export interface Registration {
  hook: HookName;
  handler: (event: any, ctx: any) => unknown;
  options: HookOptions | undefined;
}

/** A stand-in for OpenClaw's plugin API that records registrations. */
export class FakeApi implements PluginApi {
  readonly registrations: Registration[] = [];
  readonly warnings: string[] = [];
  readonly infos: string[] = [];
  readonly disposers: (() => unknown)[] = [];
  readonly logger = {
    info: (m: string) => this.infos.push(m),
    warn: (m: string) => this.warnings.push(m),
    error: (m: string) => this.warnings.push(m),
  };
  readonly lifecycle = { onDispose: (cb: () => unknown) => this.disposers.push(cb) };
  constructor(
    readonly pluginConfig: unknown = {},
    readonly config: unknown = {},
    readonly runtime: { version?: string } | undefined = { version: "2026.12.17" },
    readonly registrationMode: string | undefined = "full",
  ) {}

  on(hook: HookName, handler: (event: never, ctx: never) => unknown, options?: HookOptions): void {
    this.registrations.push({ hook, handler: handler as Registration["handler"], options });
  }

  hooks(name: HookName): Registration[] {
    return this.registrations.filter((r) => r.hook === name);
  }

  /** Run every handler of `name` like OpenClaw does and return the last result. */
  async fire(name: HookName, event: unknown, ctx: unknown = {}): Promise<unknown> {
    let result: unknown;
    for (const r of this.hooks(name)) result = await r.handler(event, ctx);
    return result;
  }
}

/** A transport that keeps every event it is given (decoded) and their raw bytes. */
export class CaptureTransport implements Transport {
  readonly raw: Uint8Array[] = [];
  failWith: Error | null = null;
  hang = false;
  delayMs = 0;
  calls = 0;

  async send(batch: Uint8Array[]): Promise<void> {
    this.calls++;
    if (this.hang) await new Promise(() => undefined);
    if (this.delayMs) await new Promise((r) => setTimeout(r, this.delayMs));
    if (this.failWith) throw this.failWith;
    this.raw.push(...batch);
  }

  get events(): any[] {
    return this.raw.map((b) => JSON.parse(Buffer.from(b).toString("utf8")));
  }

  get text(): string {
    return this.raw.map((b) => Buffer.from(b).toString("utf8")).join("\n");
  }
}

export const unreachable = (): TransportError => new TransportError("unix socket: ECONNREFUSED", true);

export function connect(
  pluginConfig: unknown = {},
  options: ConnectorOptions & { config?: unknown; runtime?: { version?: string } | undefined } = {},
): { api: FakeApi; transport: CaptureTransport; handle: ConnectorHandle } {
  const transport = (options.transport as CaptureTransport | undefined) ?? new CaptureTransport();
  const api = new FakeApi(pluginConfig, options.config ?? {}, "runtime" in options ? options.runtime : { version: "2026.12.17" });
  const handle = registerConnector(api, { flushIntervalMs: 5, flushOnExit: false, env: {}, ...options, transport });
  return { api, transport, handle };
}

export interface Fixture {
  openclaw: string;
  scenario: string;
  hooks: { hook: HookName; event: any; ctx: any }[];
}

const FIXTURES = join(import.meta.dirname, "fixtures");

export function fixtures(): Fixture[] {
  return readdirSync(FIXTURES)
    .filter((f) => f.endsWith(".json"))
    .sort()
    .map((f) => JSON.parse(readFileSync(join(FIXTURES, f), "utf8")) as Fixture);
}

export function fixture(version: string, scenario: string): Fixture {
  const f = fixtures().find((x) => x.openclaw === version && x.scenario === scenario);
  if (!f) throw new Error(`no fixture ${version} ${scenario}`);
  return f;
}

/** Replay a fixture through the connector, in the captured order. */
export async function replay(api: FakeApi, f: Fixture): Promise<void> {
  for (const h of f.hooks) await api.fire(h.hook, structuredClone(h.event), structuredClone(h.ctx));
}

/** Every "CONTENT-MARK-<n>" string found in a fixture. */
export function contentMarks(f: Fixture): string[] {
  return [...new Set(JSON.stringify(f.hooks).match(/CONTENT-MARK-\d+/g) ?? [])];
}
