// SPDX-License-Identifier: Apache-2.0
/**
 * Run the real Cline CLI headless in an isolated home, for the integration
 * tests and the end-to-end check.
 *
 * - Cline CLI 3.x (SDK runtime): `cline --json "<task>"` runs the task with
 *   tools auto-approved; the provider is read from
 *   `~/.cline/data/settings/providers.json`.
 * - Cline CLI 2.x (the legacy core shared with Cline for VS Code):
 *   `cline -y --json "<task>"`; the provider is set with `cline auth`.
 *
 * CLINE_BIN is the `cline` command (3.x: `bin/cline` of the npm package; 2.x:
 * `dist/cli.mjs`, run with Node.js).
 */
import { execFileSync, spawn } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

/** `{bin, version, flavor}`; flavor `sdk` (3.x) or `legacy` (2.x). */
export function clineInfo(bin = process.env.CLINE_BIN) {
  if (!bin) throw new Error("CLINE_BIN is not set");
  const out = execFileSync(...command(bin, ["--version"]), { encoding: "utf8", env: { PATH: process.env.PATH, HOME: process.env.HOME, NO_COLOR: "1" }, timeout: 60_000 });
  const version = /(\d+\.\d+\.\d+)/.exec(out)?.[1];
  if (!version) throw new Error(`cannot read the Cline version from ${JSON.stringify(out)}`);
  return { bin, version, flavor: Number(version.split(".")[0]) >= 3 ? "sdk" : "legacy" };
}

function command(bin, args) {
  return bin.endsWith(".mjs") || bin.endsWith(".js") ? [process.execPath, [bin, ...args]] : [bin, args];
}

/** Environment of one isolated Cline home (nothing inherited that could reach a real provider). */
export function makeHome(root, name) {
  const home = join(root, name);
  const proj = join(home, "project");
  mkdirSync(proj, { recursive: true });
  const keep = ["PATH", "LANG", "TMPDIR", "SYSTEMROOT", "TEMP", "TMP"];
  const env = Object.fromEntries(Object.entries(process.env).filter(([k]) => keep.includes(k)));
  Object.assign(env, {
    HOME: home,
    USERPROFILE: home,
    XDG_CONFIG_HOME: join(home, ".config"),
    XDG_STATE_HOME: join(home, ".local", "state"),
    XDG_DATA_HOME: join(home, ".local", "share"),
    XDG_CACHE_HOME: join(home, ".cache"),
    CLINE_TRUST_WORKSPACE: "1",
    CLINE_TELEMETRY_DISABLED: "1",
    NO_COLOR: "1",
  });
  return { home, proj, env };
}

/** Point Cline at an OpenAI-compatible base URL (the gateway) with `key` (the gateway token). */
export function configureProvider(info, h, { baseUrl, key, model }) {
  if (info.flavor === "sdk") {
    const dir = join(h.home, ".cline", "data", "settings");
    mkdirSync(dir, { recursive: true });
    const settings = { provider: "openai-compatible", apiKey: key, model, baseUrl };
    writeFileSync(
      join(dir, "providers.json"),
      JSON.stringify({ version: 1, lastUsedProvider: "openai-compatible", modes: {}, providers: { "openai-compatible": { settings, updatedAt: new Date().toISOString(), tokenSource: "manual" } } }, null, 2),
      { mode: 0o600 },
    );
    return;
  }
  execFileSync(...command(info.bin, ["auth", "-p", "openai", "-k", key, "-b", baseUrl, "-m", model]), { env: h.env, cwd: h.proj, stdio: "ignore", timeout: 60_000 });
}

/** Write Cline's MCP settings (the same file for 2.x and 3.x). */
export function writeMcpSettings(h, settings) {
  const dir = join(h.home, ".cline", "data", "settings");
  mkdirSync(dir, { recursive: true });
  const path = join(dir, "cline_mcp_settings.json");
  writeFileSync(path, JSON.stringify(settings, null, 2));
  return path;
}

const CAPTURE = (file) => `#!/bin/sh
# Test hook: keeps every payload Cline sends.
cat >> '${file}'
printf '\\n' >> '${file}'
printf '{}\\n'
`;

/** A second set of hooks that records every payload, in `dir`. Returns the capture file. */
export function captureHooks(dir) {
  mkdirSync(dir, { recursive: true });
  const file = join(dir, "captured.jsonl");
  for (const name of ["PreToolUse", "PostToolUse"]) {
    writeFileSync(join(dir, name), CAPTURE(file));
    chmodSync(join(dir, name), 0o755);
  }
  return file;
}

export function readJsonl(file) {
  if (!existsSync(file)) return [];
  return readFileSync(file, "utf8")
    .split("\n")
    .filter((l) => l.trim())
    .map((l) => JSON.parse(l));
}

/** Run one task; resolves `{code, took, out}` (`code` -1 on timeout). */
export function runCline(info, h, { prompt, hooksDir, timeoutMs = 180_000 }) {
  const args = info.flavor === "sdk" ? ["--json", prompt] : ["-y", "--json", ...(hooksDir ? ["--hooks-dir", hooksDir] : []), prompt];
  const [cmd, cmdArgs] = command(info.bin, args);
  const start = Date.now();
  return new Promise((resolve) => {
    const child = spawn(cmd, cmdArgs, { cwd: h.proj, env: h.env, stdio: ["ignore", "pipe", "pipe"] });
    let out = "";
    child.stdout.on("data", (c) => (out += c));
    child.stderr.on("data", (c) => (out += c));
    const timer = setTimeout(() => child.kill("SIGKILL"), timeoutMs);
    child.on("close", (code, signal) => {
      clearTimeout(timer);
      resolve({ code: signal ? -1 : code, took: (Date.now() - start) / 1000, out });
    });
  });
}
