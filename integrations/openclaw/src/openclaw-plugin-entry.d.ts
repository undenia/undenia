// SPDX-License-Identifier: Apache-2.0
// Minimal declaration of the one OpenClaw module the plugin imports. The
// OpenClaw host resolves it at load time; the connector does not need
// OpenClaw's own type declarations to build.
declare module "openclaw/plugin-sdk/plugin-entry" {
  export interface PluginConfigSchema {
    safeParse(value: unknown): { success: true; data?: unknown } | { success: false; error: { issues: { path: (string | number)[]; message: string }[] } };
    jsonSchema: Record<string, unknown>;
  }
  export interface PluginEntryOptions<Api> {
    id: string;
    name: string;
    description: string;
    configSchema?: PluginConfigSchema | (() => PluginConfigSchema);
    register(api: Api): void;
  }
  export function definePluginEntry<Api>(options: PluginEntryOptions<Api>): unknown;
}
