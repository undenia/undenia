// SPDX-License-Identifier: Apache-2.0
export const ANSWER_TEXT: string;
export const TOOL_ARG: string;
export interface FakeProvider {
  port: number;
  url: string;
  requests: { url: string; headers: Record<string, unknown>; body: any }[];
  close(): Promise<void>;
}
export function startFakeProvider(options?: { answer?: string; port?: number }): Promise<FakeProvider>;
