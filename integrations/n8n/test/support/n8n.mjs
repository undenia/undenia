// SPDX-License-Identifier: Apache-2.0
/**
 * Drive a real n8n headless, for the integration tests, the capture script
 * and the end-to-end script: a throwaway user folder (SQLite), credentials
 * and workflows imported with the n8n CLI.
 *
 * n8n is not a dependency of this package (it is fair-code, under the
 * Sustainable Use License): CI installs the version under test in a scratch
 * folder and points `N8N_BIN` at its `bin/n8n` (and `N8N_NODE` at the Node.js
 * binary to run it with, when n8n needs another Node.js than the tests).
 *
 * Workflows run the production way: imported, activated (published on n8n
 * 2.x), then `n8n start` and a POST to their webhooks.
 */
import { execFile, spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, openSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
export const PKG_DIR = resolve(here, "..", "..");

/** The n8n launcher, or null when N8N_BIN is not set (integration tests are then skipped). */
export function n8nBin() {
  return process.env.N8N_BIN ? resolve(process.env.N8N_BIN) : null;
}

/** The version of the n8n under test, read next to its launcher. */
export function n8nVersion(bin = n8nBin()) {
  if (!bin) return null;
  return JSON.parse(readFileSync(join(dirname(bin), "..", "package.json"), "utf8")).version;
}

/** Major.minor of the version, as numbers. */
export function n8nAtLeast(major, minor = 0, version = n8nVersion()) {
  if (!version) return false;
  const [ma, mi] = version.split(".").map(Number);
  return ma > major || (ma === major && mi >= minor);
}

function run(bin, args, env, timeoutMs = 240_000) {
  const node = process.env.N8N_NODE ?? process.execPath;
  return new Promise((res, rej) => {
    execFile(node, [bin, ...args], { env, timeout: timeoutMs, maxBuffer: 256 * 1024 * 1024 }, (err, stdout, stderr) => {
      if (err) {
        err.stdout = stdout;
        err.stderr = stderr;
        rej(err);
      } else res({ stdout, stderr });
    });
  });
}

/**
 * A throwaway n8n instance (a user folder). `env` is added to every command:
 * custom extensions (our built package), SSRF settings, external hooks...
 */
/** @param {{ env?: Record<string, string>, extensions?: string[] }} [options] */
export function createInstance({ env = {}, extensions = [] } = {}) {
  const bin = n8nBin();
  if (!bin) throw new Error("N8N_BIN is not set");
  const folder = mkdtempSync(join(tmpdir(), "undenia-n8n-"));
  mkdirSync(join(folder, ".n8n"), { recursive: true });
  const baseEnv = {
    PATH: process.env.PATH ?? "",
    HOME: folder,
    N8N_USER_FOLDER: folder,
    N8N_ENCRYPTION_KEY: "undenia-test-encryption-key-not-secret",
    N8N_DIAGNOSTICS_ENABLED: "false",
    N8N_VERSION_NOTIFICATIONS_ENABLED: "false",
    N8N_TEMPLATES_ENABLED: "false",
    N8N_PERSONALIZATION_ENABLED: "false",
    N8N_RUNNERS_ENABLED: "false",
    N8N_BLOCK_ENV_ACCESS_IN_NODE: "false",
    N8N_LOG_LEVEL: "info",
    N8N_LOG_OUTPUT: "console",
    DB_SQLITE_POOL_SIZE: "1",
    NODE_NO_WARNINGS: "1",
    NO_COLOR: "1",
    ...(extensions.length ? { N8N_CUSTOM_EXTENSIONS: extensions.join(";") } : {}),
    ...env,
  };
  return {
    folder,
    env: baseEnv,
    /** Import credentials (plain, unencrypted objects with their `id`). */
    async importCredentials(credentials) {
      const file = join(folder, "credentials.json");
      writeFileSync(file, JSON.stringify(credentials));
      await run(bin, ["import:credentials", `--input=${file}`], baseEnv);
    },
    /** Import workflows (objects with their `id`). */
    async importWorkflows(workflows) {
      const file = join(folder, "workflows.json");
      writeFileSync(file, JSON.stringify(workflows));
      await run(bin, ["import:workflow", `--input=${file}`], baseEnv);
    },
    /** Activate (n8n 1.x) or publish (n8n 2.x) workflows, before `start`. */
    async activate(ids) {
      if (n8nAtLeast(2, 0)) {
        for (const id of ids) await run(bin, ["publish:workflow", `--id=${id}`], baseEnv);
      } else {
        for (const id of ids) await run(bin, ["update:workflow", `--id=${id}`, "--active=true"], baseEnv);
      }
    },
    /** Start `n8n start` on `port`; resolves once it serves its health check. */
    async start(port, extraEnv = {}) {
      const env = { ...baseEnv, N8N_PORT: String(port), N8N_LISTEN_ADDRESS: "127.0.0.1", N8N_HOST: "127.0.0.1", WEBHOOK_URL: `http://127.0.0.1:${port}/`, ...extraEnv };
      const log = openSync(join(folder, "n8n.log"), "w");
      const node = process.env.N8N_NODE ?? process.execPath;
      const child = spawn(node, [bin, "start"], { env, stdio: ["ignore", log, log] });
      this.child = child;
      this.port = port;
      const deadline = Date.now() + 180_000;
      while (Date.now() < deadline) {
        if (child.exitCode !== null) throw new Error(`n8n exited with ${child.exitCode}: ${readFileSync(join(folder, "n8n.log"), "utf8").slice(-3000)}`);
        try {
          const r = await fetch(`http://127.0.0.1:${port}/healthz/readiness`);
          if (r.ok) return;
        } catch {
          /* not yet */
        }
        await new Promise((r) => setTimeout(r, 500));
      }
      throw new Error("n8n did not start in time");
    },
    /**
     * POST to a production webhook; resolves with `{ status, text, ms }`.
     * Retries while n8n is still registering the webhooks of active
     * workflows (404 right after start).
     */
    async webhook(path, body = {}) {
      const deadline = Date.now() + 60_000;
      for (;;) {
        const started = Date.now();
        const r = await fetch(`http://127.0.0.1:${this.port}/webhook/${path}`, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(body),
          signal: AbortSignal.timeout(120_000),
        });
        const text = await r.text();
        if (r.status !== 404 || Date.now() > deadline) return { status: r.status, text, ms: Date.now() - started };
        await new Promise((res) => setTimeout(res, 1000));
      }
    },
    log() {
      try {
        return readFileSync(join(folder, "n8n.log"), "utf8");
      } catch {
        return "";
      }
    },
    async stop() {
      const child = this.child;
      if (!child || child.exitCode !== null) return;
      child.kill("SIGTERM");
      await new Promise((r) => {
        const t = setTimeout(() => {
          child.kill("SIGKILL");
          r();
        }, 30_000);
        child.on("exit", () => {
          clearTimeout(t);
          r();
        });
      });
    },
  };
}
