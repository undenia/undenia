// SPDX-License-Identifier: Apache-2.0
import { fileURLToPath } from "node:url";

import { defineConfig } from "vitest/config";

export default defineConfig({
  // n8n provides n8n-workflow at run time; unit tests use a small stand-in.
  resolve: { alias: { "n8n-workflow": fileURLToPath(new URL("test/support/n8n-workflow-stub.ts", import.meta.url)) } },
  test: {
    include: ["test/**/*.test.ts"],
    testTimeout: 30_000,
    hookTimeout: 600_000,
    coverage: {
      provider: "v8",
      include: ["nodes/**/*.ts", "credentials/**/*.ts"],
      reporter: ["text"],
      thresholds: { lines: 90, functions: 90, branches: 85, statements: 90 },
    },
  },
});
