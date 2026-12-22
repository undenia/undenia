// SPDX-License-Identifier: Apache-2.0
/**
 * Run the real `opencode` binary headless (`opencode run --format json`) in a
 * throw-away git project, with a fake OpenAI-compatible provider, a fake MCP
 * server and a list of plugins. Used by the integration tests, the fixture
 * capture script and the end-to-end script.
 *
 * Isolation: HOME, XDG_* directories and the project live in a temporary
 * directory; models.dev, auto-update, LSP downloads and Claude Code files are
 * disabled. `OPENCODE_SHARED_HOME` (optional) keeps OpenCode's npm cache and
 * config dependencies between runs, which saves a minute per run.
 */
import { spawn, execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
export const FAKE_MCP = join(here, "fake-mcp.mjs");
export const SECRET_FILE_TEXT = "SECRET-CONTENT-MARK-6 bob salary";
export const PROVIDER_KEY = "provider-key-TEST-0002";

/** The opencode binary: OPENCODE_BIN, else `opencode` on PATH. */
export function opencodeBin() {
  return process.env.OPENCODE_BIN || "opencode";
}

export function opencodeVersion(bin = opencodeBin()) {
  return execFileSync(bin, ["--version"], { encoding: "utf8" }).trim();
}

/**
 * @param {object} o
 * @param {string} o.scenario       fake provider scenario (see fake-provider.mjs)
 * @param {string} o.providerUrl    base URL of the OpenAI-compatible provider (fake, or undenia-gateway)
 * @param {Array<string|[string, object]>} o.plugins
 * @param {object} [o.permission]   OpenCode `permission` config
 * @param {Record<string,string>} [o.env]
 * @param {string[]} [o.args]       extra `opencode run` arguments
 * @param {number} [o.timeoutMs]
 * @param {Record<string,string>} [o.headers] provider headers
 */
export async function runOpencode(o) {
  const work = mkdtempSync(join(tmpdir(), "opencode-undenia-"));
  const proj = join(work, "proj");
  const shared = process.env.OPENCODE_SHARED_HOME || join(work, "home");
  mkdirSync(proj, { recursive: true });
  mkdirSync(shared, { recursive: true });
  // A project with a commit: without one OpenCode treats the run as "global"
  // and scans far more than the project.
  const git = (...args) => execFileSync("git", args, { cwd: proj, stdio: "ignore" });
  git("init", "-q");
  writeFileSync(join(proj, "SECRET-FILE.txt"), SECRET_FILE_TEXT + "\n");
  git("add", "-A");
  git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "init");
  const config = {
    $schema: "https://opencode.ai/config.json",
    provider: {
      fake: {
        npm: "@ai-sdk/openai-compatible",
        name: "Fake",
        options: { baseURL: o.providerUrl, apiKey: o.apiKey ?? PROVIDER_KEY, ...(o.headers ? { headers: o.headers } : {}) },
        models: { "fake-model": { name: "Fake model", tool_call: true } },
      },
    },
    model: "fake/fake-model",
    small_model: "fake/fake-model",
    plugin: o.plugins,
    mcp: { fakemcp: { type: "local", command: [process.execPath, FAKE_MCP] } },
    permission: o.permission ?? {},
    autoupdate: false,
    share: "disabled",
  };
  writeFileSync(join(proj, "opencode.json"), JSON.stringify(config, null, 2));
  const inherited = Object.fromEntries(Object.entries(process.env).filter(([k]) => !k.startsWith("UNDENIA_") && !k.startsWith("OPENCODE_")));
  const env = {
    ...inherited,
    // OpenCode reads $PWD: it must match the child's working directory.
    PWD: proj,
    HOME: shared,
    XDG_CONFIG_HOME: join(shared, ".config"),
    XDG_CACHE_HOME: join(shared, ".cache"),
    XDG_DATA_HOME: join(work, "data"),
    XDG_STATE_HOME: join(work, "state"),
    OPENCODE_DISABLE_MODELS_FETCH: "1",
    OPENCODE_DISABLE_AUTOUPDATE: "1",
    OPENCODE_DISABLE_LSP_DOWNLOAD: "1",
    OPENCODE_DISABLE_CLAUDE_CODE: "1",
    NO_PROXY: [process.env.NO_PROXY, "127.0.0.1", "localhost"].filter(Boolean).join(","),
    ...o.env,
  };
  const args = ["run", "--format", "json", ...(o.args ?? []), `SCENARIO:${o.scenario} please`];
  const child = spawn(opencodeBin(), args, { cwd: proj, env, stdio: ["ignore", "pipe", "pipe"] });
  let stdout = "";
  let stderr = "";
  child.stdout.on("data", (c) => (stdout += c));
  child.stderr.on("data", (c) => (stderr += c));
  const timeoutMs = o.timeoutMs ?? 180_000;
  const code = await new Promise((resolve) => {
    const timer = setTimeout(() => {
      child.kill("SIGKILL");
      resolve("timeout");
    }, timeoutMs);
    child.on("exit", (c, signal) => {
      clearTimeout(timer);
      resolve(c ?? signal);
    });
  });
  const events = stdout
    .split("\n")
    .filter((l) => l.startsWith("{"))
    .map((l) => {
      try {
        return JSON.parse(l);
      } catch {
        return null;
      }
    })
    .filter(Boolean);
  return { code, stdout, stderr, events, work, proj };
}
