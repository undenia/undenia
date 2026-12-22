// SPDX-License-Identifier: Apache-2.0
import { defineConfig } from "tsup";

export default defineConfig({
  entry: { index: "src/index.ts", edge: "src/edge.ts" },
  format: ["esm", "cjs"],
  dts: true,
  sourcemap: true,
  clean: true,
  target: "es2022",
  platform: "neutral",
  external: ["@undenia/sdk", "@undenia/sdk/node", "ai", /^node:/],
  treeshake: true,
  shims: true,
});
