// SPDX-License-Identifier: Apache-2.0
// Stand-in for OpenClaw's `openclaw/plugin-sdk/plugin-entry` in unit tests:
// the real definePluginEntry returns the same object (with a lazy configSchema).
export function definePluginEntry<T>(options: T): T {
  return options;
}
