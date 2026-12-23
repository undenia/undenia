// SPDX-License-Identifier: Apache-2.0
// Copy the node's icons and codex file next to the compiled node (n8n loads
// them from dist/).
import { copyFileSync, mkdirSync, readdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
for (const dir of ["nodes/Undenia"]) {
  mkdirSync(join(root, "dist", dir), { recursive: true });
  for (const f of readdirSync(join(root, dir))) {
    if (f.endsWith(".svg") || f.endsWith(".node.json")) copyFileSync(join(root, dir, f), join(root, "dist", dir, f));
  }
}
