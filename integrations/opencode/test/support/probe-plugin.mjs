// SPDX-License-Identifier: Apache-2.0
// Records every hook call OpenCode makes, as JSON lines in PROBE_OUT. Used by
// capture.mjs to refresh the test fixtures from a real OpenCode.
import { appendFileSync } from "node:fs";

const out = process.env.PROBE_OUT;
const write = (hook, input, output) => appendFileSync(out, JSON.stringify({ hook, input, output }) + "\n");

export const Probe = async (_ctx, options) => {
  write("init", { options: options ?? null }, null);
  const hook = (name) => async (input, output) => write(name, input, output);
  return {
    event: async (input) => write("event", input, null),
    config: async (input) => write("config", { mcp: Object.keys(input?.mcp ?? {}) }, null),
    "chat.message": hook("chat.message"),
    "chat.params": async (input) => write("chat.params", { sessionID: input.sessionID, agent: input.agent }, null),
    "permission.ask": hook("permission.ask"),
    "tool.execute.before": hook("tool.execute.before"),
    "tool.execute.after": hook("tool.execute.after"),
  };
};
