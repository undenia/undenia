// SPDX-License-Identifier: Apache-2.0
// Integration tests: run the real `opencode` binary (OPENCODE_BIN) with this
// plugin and a fake OpenAI-compatible provider. Slow; run by CI and on demand.
import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    include: ["test/integration/**/*.test.ts"],
    testTimeout: 240_000,
    hookTimeout: 240_000,
    fileParallelism: false,
  },
});
