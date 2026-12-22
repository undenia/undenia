// SPDX-License-Identifier: Apache-2.0
export const PROMPT: string;
export const SYSTEM: string;
export const RESULT: string;
export const BOOM: string;
export const PROVIDER_KEY: string;
export function makeTools(): Record<string, unknown>;
export interface ScenarioOptions {
  providerUrl: string;
  apiKey?: string;
  modelId?: string;
  scenario?: string | undefined;
  stream?: boolean | undefined;
  stopAfterParts?: number | undefined;
  abort?: AbortController | undefined;
  middleware?: unknown;
  wrapTools?: (tools: Record<string, any>) => Record<string, unknown>;
  providerOptions?: unknown;
  extra?: unknown;
}
export function runScenario(o: ScenarioOptions): Promise<{ text: string; error: string | undefined; toolErrors: number }>;
