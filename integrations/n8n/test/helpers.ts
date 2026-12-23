// SPDX-License-Identifier: Apache-2.0
/** A fake n8n execution context for the Undenia node. */
import type { IExecuteFunctions, IHttpRequestOptions } from "n8n-workflow";

export interface FakeOptions {
  items?: Record<string, unknown>[];
  params?: Record<string, unknown> | ((name: string, i: number) => unknown);
  credentials?: Record<string, unknown>;
  send?: (request: IHttpRequestOptions) => Promise<unknown>;
  continueOnFail?: boolean;
  workflow?: { id?: string; name?: string };
}

export interface Fake {
  ctx: IExecuteFunctions;
  requests: IHttpRequestOptions[];
  warnings: string[];
  credentialType: string[];
}

export function fakeContext(o: FakeOptions = {}): Fake {
  const requests: IHttpRequestOptions[] = [];
  const warnings: string[] = [];
  const credentialType: string[] = [];
  const items = (o.items ?? [{ hello: "world" }]).map((json) => ({ json }));
  const param = (name: string, i: number, fallback: unknown): unknown => {
    if (typeof o.params === "function") {
      const v = o.params(name, i);
      return v === undefined ? fallback : v;
    }
    return o.params && name in o.params ? o.params[name] : fallback;
  };
  const ctx = {
    getInputData: () => items,
    getNodeParameter: (name: string, i: number, fallback?: unknown) => param(name, i, fallback),
    getNode: () => ({ id: "node-1", name: "Declare payment", type: "CUSTOM.undenia", typeVersion: 1 }),
    getWorkflow: () => ({ id: "wf1", name: "Payments", active: true, ...o.workflow }),
    getExecutionId: () => "42",
    getCredentials: async () => o.credentials ?? { url: "https://gateway.test:8787", token: "t", ignoreSslIssues: false },
    continueOnFail: () => o.continueOnFail ?? false,
    logger: {
      warn: (m: string) => {
        warnings.push(m);
      },
      debug: () => undefined,
    },
    helpers: {
      httpRequestWithAuthentication: async (type: string, request: IHttpRequestOptions) => {
        credentialType.push(type);
        requests.push(request);
        return o.send ? o.send(request) : { accepted: 1 };
      },
    },
  } as unknown as IExecuteFunctions;
  return { ctx, requests, warnings, credentialType };
}

/** The events of the requests sent so far. */
export function sentEvents(requests: IHttpRequestOptions[]): any[] {
  return requests.flatMap((r) => (JSON.parse(String(r.body)) as { events: unknown[] }).events);
}

export const tick = () => new Promise((r) => setImmediate(r));
