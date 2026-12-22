// SPDX-License-Identifier: Apache-2.0
// Runs the plugin inside a real OpenClaw (`openclaw agent exec`) with a fake
// OpenAI-compatible provider. Needs OPENCLAW_BIN and a built plugin (pnpm build).
import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    include: ["test/integration/**/*.test.ts"],
    testTimeout: 300_000,
    hookTimeout: 120_000,
    fileParallelism: false,
  },
});
