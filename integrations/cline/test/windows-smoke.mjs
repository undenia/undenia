#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * Windows check of the PowerShell hook files (run by CI on windows-latest).
 *
 * Installs the hooks with `undenia-cline-hooks install`, runs each `.ps1` the
 * way Cline for VS Code does (`powershell -NoProfile -NonInteractive
 * -ExecutionPolicy Bypass -File <hook>`) with payloads on stdin, and checks
 * that the hook prints the allow line, exits 0, and declares the events to a
 * named pipe with the hashes of the bytes Cline sent (non-ASCII included:
 * PowerShell must not re-encode them).
 */
import { execFileSync, spawn } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import net from "node:net";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { contentSha256 } from "@undenia/sdk";

const here = dirname(fileURLToPath(import.meta.url));
const cliJs = resolve(here, "..", "dist", "cli.js");

function check(condition, message) {
  console.log(`${condition ? "ok  " : "FAIL"} ${message}`);
  if (!condition) throw new Error(`check failed: ${message}`);
}

if (process.platform !== "win32") {
  console.log("skipped: not Windows");
  process.exit(0);
}

const work = mkdtempSync(join(tmpdir(), "undenia-cline-win-"));
const pipeName = `undenia-cline-smoke-${process.pid}`;
const lines = [];
const server = net.createServer((socket) => {
  let buf = "";
  socket.on("data", (c) => {
    buf += c.toString("utf8");
    const parts = buf.split("\n");
    buf = parts.pop() ?? "";
    lines.push(...parts.filter(Boolean));
  });
});
await new Promise((r) => server.listen(`\\\\.\\pipe\\${pipeName}`, r));

const hooksDir = join(work, "Hooks");
const configPath = join(work, "cline-hooks.json");
const mcp = join(work, "mcp.json");
writeFileSync(mcp, "{}");
execFileSync(
  process.execPath,
  [cliJs, "install", "--hooks-dir", hooksDir, "--config", configPath, "--endpoint", `pipe://${pipeName}`, "--mode", "pre-and-post", "--cline-version", "0.0.0", "--state-dir", join(work, "state"), "--mcp-settings", mcp],
  { stdio: "inherit" },
);

const input = { commands: ["echo café — 日本語"] };
const pre = { hookName: "tool_call", taskId: "conv_w", workspaceRoots: ["C:\\work"], tool_call: { id: "call_w", name: "run_commands", input } };
const post = {
  hookName: "tool_result",
  taskId: "conv_w",
  workspaceRoots: ["C:\\work"],
  tool_result: { id: "call_w", name: "run_commands", input, output: [{ query: "q", result: "café\n", success: true }], durationMs: 3 },
};

/** Run a hook asynchronously: the named pipe server lives in this process and must keep serving. */
function runPs1(name, input) {
  return new Promise((res) => {
    const child = spawn("powershell", ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", join(hooksDir, `${name}.ps1`)]);
    let stdout = "";
    let stderr = "";
    child.stdout.on("data", (c) => (stdout += c));
    child.stderr.on("data", (c) => (stderr += c));
    const timer = setTimeout(() => child.kill(), 60_000);
    child.on("close", (status) => {
      clearTimeout(timer);
      console.log(stdout.trim(), stderr.trim());
      res({ status, stdout });
    });
    child.stdin.end(input);
  });
}

for (const [name, payload] of [["PreToolUse", pre], ["PostToolUse", post]]) {
  const r = await runPs1(name, Buffer.from(JSON.stringify(payload), "utf8"));
  check(r.status === 0, `${name}.ps1 exits 0`);
  check(r.stdout.trim() === '{"cancel":false}', `${name}.ps1 prints the allow line`);
}

await new Promise((r) => setTimeout(r, 500));
const events = lines.map((l) => JSON.parse(l));
let log;
try {
  log = readFileSync(join(work, "state", "cline-hooks.log"), "utf8");
} catch {
  log = "(no log)";
}
console.log(`hook log: ${log}`);
console.log(`hook files: ${readFileSync(join(hooksDir, "PostToolUse.ps1"), "utf8")}`);
check(events.map((e) => e.kind).join() === "mcp.call,mcp.result", "call, then result, declared to the named pipe");
check(events[0].data.args_sha256 === contentSha256(input), "args_sha256 is the hash of the bytes Cline sent (non-ASCII intact)");
check(events[1].data.result_sha256 === contentSha256(post.tool_result.output), "result_sha256 matches");
check(!lines.join("\n").includes("café"), "no content in the events");

// A garbage payload: still the allow line, exit 0.
const bad = await runPs1("PostToolUse", "not json");
check(bad.status === 0 && bad.stdout.trim() === '{"cancel":false}', "a bad payload is allowed and logged");
check(readFileSync(join(work, "state", "cline-hooks.log"), "utf8").includes("SyntaxError"), "the error is logged");
server.close();
console.log("all checks passed");
