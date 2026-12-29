// SPDX-License-Identifier: Apache-2.0
/**
 * Fake `undenia-gateway` for the integration tests and the capture script:
 * accepts `POST /v1/declared` with the expected Bearer token and records the
 * request bodies. `mode: "hang"` never answers (to prove that the Undenia
 * node does not wait for a stuck gateway in its default mode).
 */
import http from "node:http";

/** @param {{ token?: string, mode?: "ok" | "hang", port?: number }} [options] */
export async function startFakeGateway({ token, mode = "ok", port = 0 } = {}) {
  const bodies = [];
  const pending = [];
  const server = http.createServer((req, res) => {
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      if (mode === "hang") {
        pending.push(res);
        return;
      }
      if (req.method !== "POST" || req.url !== "/v1/declared") {
        res.writeHead(404).end();
        return;
      }
      if (req.headers.authorization !== `Bearer ${token}`) {
        res.writeHead(401, { "content-type": "application/json" }).end(JSON.stringify({ error: "invalid gateway token" }));
        return;
      }
      let body;
      try {
        body = JSON.parse(raw);
      } catch {
        res.writeHead(400).end();
        return;
      }
      bodies.push(body);
      res.writeHead(202, { "content-type": "application/json" }).end(JSON.stringify({ accepted: body.events?.length ?? 0 }));
    });
  });
  await new Promise((resolve) => server.listen(port, "127.0.0.1", resolve));
  const { port: actual } = server.address();
  return {
    url: `http://127.0.0.1:${actual}`,
    bodies,
    events: () => bodies.flatMap((b) => b.events ?? []),
    close: () =>
      new Promise((resolve) => {
        for (const res of pending) res.destroy();
        server.closeAllConnections?.();
        server.close(() => resolve());
      }),
  };
}
