// SPDX-License-Identifier: Apache-2.0
// A stand-in for the local sensor: a Unix socket that collects the declared
// events (one JSON object per line), for the integration tests.
import { mkdtempSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";

export async function startCollector() {
  const dir = mkdtempSync(join(tmpdir(), "undenia-sock-"));
  const path = join(dir, "sdk.sock");
  const raw = [];
  const server = createServer((sock) => {
    let buf = "";
    sock.on("data", (c) => (buf += c.toString()));
    sock.on("end", () => raw.push(...buf.split("\n").filter(Boolean)));
    sock.on("error", () => undefined);
  });
  await new Promise((resolve) => server.listen(path, resolve));
  return {
    endpoint: `unix://${path}`,
    raw,
    get events() {
      return raw.map((l) => JSON.parse(l));
    },
    clear: () => raw.splice(0),
    close: () => new Promise((resolve) => server.close(() => resolve())),
  };
}
