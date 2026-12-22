#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * End-to-end check of the OpenCode connector.
 *
 * Starts, on loopback only:
 *
 *     fake OpenAI provider ◀── undenia-gateway ◀── opencode run (fake/fake-model)
 *                                    ▲                     │
 *                                    └── TLS terminator ◀──┘ declared events (opencode-undenia)
 *
 * OpenCode sends its model calls through `undenia-gateway` (provider
 * `baseURL` = the gateway, `apiKey` = the agent's gateway token): the gateway
 * records what really leaves for the provider, signed with its own key. The
 * plugin declares each tool call to the same gateway (`POST /v1/declared`).
 * At the end the gateway journal is exported and checked with
 * `undenia-verify` (Rust), `undenia-verify-py` (Python) and
 * `undenia-verify-js` (TypeScript), and the script asserts that the declared
 * events are there and that no argument, output, prompt, answer or key leaked.
 *
 * Usage (from integrations/opencode, after `cargo build -p undenia-gateway -p undenia-verify`,
 * `pnpm build` here and in sdks/typescript, and `uv sync` in sdks/python):
 *
 *     OPENCODE_BIN=$(which opencode) node e2e/run.mjs --bin-dir ../../target/debug
 *
 * Exit code 0 when every check passes.
 */
import { execFileSync, spawn } from "node:child_process";
import { existsSync, mkdtempSync, openSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import net from "node:net";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import tls from "node:tls";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";

import { ANSWER_TEXT, startFakeProvider } from "../test/support/fake-provider.mjs";
import { opencodeVersion, runOpencode, SECRET_FILE_TEXT } from "../test/support/opencode.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const pkgDir = resolve(here, "..");
const repo = resolve(pkgDir, "..", "..");
const PROVIDER_KEY = "provider-key-TEST-0003";

const { values: args } = parseArgs({ options: { "bin-dir": { type: "string" }, keep: { type: "boolean" } } });
if (!args["bin-dir"]) {
  console.error("usage: node e2e/run.mjs --bin-dir <dir with undenia-gateway and undenia-verify>");
  process.exit(3);
}
const gatewayBin = resolve(args["bin-dir"], "undenia-gateway");
const verifyBin = resolve(args["bin-dir"], "undenia-verify");

function check(condition, message) {
  console.log(`${condition ? "ok  " : "FAIL"} ${message}`);
  if (!condition) process.exit(1);
}

function freePort() {
  return new Promise((res) => {
    const s = net.createServer();
    s.listen(0, "127.0.0.1", () => {
      const { port } = s.address();
      s.close(() => res(port));
    });
  });
}

async function waitPort(port, timeoutMs = 60_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const ok = await new Promise((res) => {
      const s = net.connect(port, "127.0.0.1", () => {
        s.destroy();
        res(true);
      });
      s.on("error", () => res(false));
    });
    if (ok) return;
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error(`timeout waiting for port ${port}`);
}

/** HTTPS on tlsPort forwarded to plain HTTP on targetPort: the SDK only talks HTTPS to a gateway. */
function tlsTerminator(cert, key, tlsPort, targetPort) {
  const server = tls.createServer({ cert, key, minVersion: "TLSv1.3" }, (client) => {
    const upstream = net.connect(targetPort, "127.0.0.1");
    client.pipe(upstream).pipe(client);
    const done = () => {
      client.destroy();
      upstream.destroy();
    };
    client.on("error", done);
    upstream.on("error", done);
  });
  return new Promise((res) => server.listen(tlsPort, "127.0.0.1", () => res(server)));
}

const work = mkdtempSync(join(tmpdir(), "undenia-opencode-e2e-"));
console.log(`work directory: ${work}`);
const version = opencodeVersion();
console.log(`opencode ${version}`);
check(existsSync(join(pkgDir, "dist", "index.js")), "plugin is built (pnpm build)");

const provider = await startFakeProvider();
const [gwPort, adminPort, tlsPort, deadPort] = [await freePort(), await freePort(), await freePort(), await freePort()];

const certFile = join(work, "cert.pem");
const keyFile = join(work, "key.pem");
execFileSync(
  "openssl",
  [
    "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-subj", "/CN=localhost", "-days", "1",
    "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1", "-keyout", keyFile, "-out", certFile,
  ],
  { stdio: "ignore" },
);
const terminator = await tlsTerminator(readFileSync(certFile), readFileSync(keyFile), tlsPort, gwPort);

const keygen = () => execFileSync(gatewayBin, ["keygen"], { encoding: "utf8" }).trim();
const gwEnv = {
  ...process.env,
  UNDENIA_GATEWAY_SIGNING_KEY: keygen(),
  UNDENIA_GATEWAY_TOKEN_KEY: keygen(),
  UNDENIA_GATEWAY_ADMIN_TOKEN: keygen() + keygen(),
  FAKE_PROVIDER_KEY: PROVIDER_KEY,
};
const gwCfg = join(work, "gateway.yaml");
writeFileSync(
  gwCfg,
  `listen: 127.0.0.1:${gwPort}
admin_listen: 127.0.0.1:${adminPort}
data_dir: ${join(work, "gateway-data")}
identity:
  signing_key: { env: UNDENIA_GATEWAY_SIGNING_KEY }
auth:
  token_key: { env: UNDENIA_GATEWAY_TOKEN_KEY }
admin:
  token: { env: UNDENIA_GATEWAY_ADMIN_TOKEN }
upstreams:
  - name: openai
    kind: openai
    base_url: http://127.0.0.1:${provider.port}
    api_key: { env: FAKE_PROVIDER_KEY }
recording:
  store_bodies: false
  checkpoint_every_secs: 1
sink:
  kind: none
`,
);
const token = execFileSync(gatewayBin, ["token", "--config", gwCfg, "--agent", "opencode-dev-1", "--name", "OpenCode on dev-1", "--ttl", "3600"], {
  encoding: "utf8",
  env: gwEnv,
}).trim();

const gwLog = openSync(join(work, "gateway.log"), "w");
const gateway = spawn(gatewayBin, ["serve", "--config", gwCfg], { env: gwEnv, stdio: ["ignore", gwLog, gwLog] });
await waitPort(gwPort);

const gatewayUrl = `http://127.0.0.1:${gwPort}/openai/v1`;
const pluginEnv = {
  UNDENIA_ENDPOINT: `https://localhost:${tlsPort}`,
  UNDENIA_TOKEN: token,
  UNDENIA_CA_FILE: certFile,
};
const plugin = (options = {}) => [[`file://${pkgDir}`, options]];

// 1. Default mode: shell, file read, MCP tool, subagent, permission prompt.
const runs = {};
for (const scenario of ["multi", "mcp", "subagent", "read-missing"]) {
  runs[scenario] = await runOpencode({ scenario, providerUrl: gatewayUrl, apiKey: token, plugins: plugin(), env: pluginEnv });
  check(runs[scenario].code === 0, `opencode run (${scenario}) through undenia-gateway`);
}
runs.permission = await runOpencode({
  scenario: "bash",
  providerUrl: gatewayUrl,
  apiKey: token,
  plugins: plugin(),
  env: pluginEnv,
  permission: { bash: "ask" },
});
const answered = runs.multi.events.some((e) => e.type === "text" && e.part?.text === ANSWER_TEXT);
check(answered, "the provider's answer came back through the gateway");

// 2. Strict mode, Undenia up: the tool runs.
runs.strict = await runOpencode({ scenario: "write", providerUrl: gatewayUrl, apiKey: token, plugins: plugin({ strict: true }), env: pluginEnv });
check(existsSync(join(runs.strict.proj, "out.txt")), "strict mode: the tool ran when Undenia accepted the call");

// 3. Strict mode, Undenia down (nothing listens on deadPort): the tool is blocked.
runs.strictDown = await runOpencode({
  scenario: "write",
  providerUrl: gatewayUrl,
  apiKey: token,
  plugins: plugin({ strict: true, strictTimeout: 1 }),
  env: { ...pluginEnv, UNDENIA_ENDPOINT: `https://localhost:${deadPort}` },
});
check(!existsSync(join(runs.strictDown.proj, "out.txt")), "strict mode: the tool was blocked when Undenia was down");
const blocked = runs.strictDown.events.find((e) => e.type === "tool_use" && e.part?.tool === "write");
check(blocked?.part?.state?.status === "error" && /Undenia strict mode/.test(blocked.part.state.error), "strict mode: OpenCode reports the refusal");

await new Promise((r) => setTimeout(r, 3000)); // gateway checkpoint (1 s)
gateway.kill("SIGTERM");
await new Promise((r) => gateway.on("exit", r));
terminator.close();
await provider.close();

const exportFile = join(work, "export.jsonl");
writeFileSync(exportFile, execFileSync(gatewayBin, ["export", "--config", gwCfg], { env: gwEnv }));
const identity = JSON.parse(execFileSync(gatewayBin, ["identity", "--config", gwCfg], { env: gwEnv, encoding: "utf8" }));
const keysFile = join(work, "keys.json");
writeFileSync(keysFile, JSON.stringify({ v: 2, sensors: { [identity.sensor]: [{ key: identity.public_key, from_seq: 0, until_seq: null }] } }));

function verify(label, cmd, cmdArgs, options = {}) {
  try {
    const out = execFileSync(cmd, cmdArgs, { encoding: "utf8", ...options });
    console.log(out.trim());
    check(true, `${label}: intact`);
  } catch (e) {
    console.log(String(e.stdout ?? "").trim(), String(e.stderr ?? "").trim());
    check(false, `${label}: intact (exit ${e.status})`);
  }
}
verify("undenia-verify", verifyBin, [exportFile, "--keys", keysFile]);
verify("undenia-verify-py", "uv", ["run", "--quiet", "--project", join(repo, "sdks", "python"), "undenia-verify-py", exportFile, "--keys", keysFile]);
verify("undenia-verify-js", process.execPath, [join(repo, "sdks", "typescript", "dist", "cli.js"), exportFile, "--keys", keysFile]);

const raw = readFileSync(exportFile, "utf8");
const mustNotLeak = {
  "shell command output": "TOOL-OUT-MARK",
  "prompt": "SCENARIO:",
  "answer": ANSWER_TEXT,
  "file content": SECRET_FILE_TEXT,
  "word from the file": "salary",
  "MCP argument": "MCP-ARG-MARK",
  "MCP result": "MCP-RESULT-MARK",
  "written content": "WRITTEN-MARK",
  "missing file name": "no-such-file",
  "provider key": PROVIDER_KEY,
  "gateway token": token,
};
for (const [label, value] of Object.entries(mustNotLeak)) check(!raw.includes(value), `export does not contain the ${label}`);

const events = raw
  .split("\n")
  .filter(Boolean)
  .map((l) => JSON.parse(l))
  .filter((e) => typeof e.kind === "string");
const declared = events.filter((e) => e.data?.source === "declared");
const fromOpencode = declared.filter((e) => e.data?.via?.name === "opencode");
const tools = (name) => fromOpencode.filter((e) => e.data.tool === name);
check(fromOpencode.every((e) => e.agent.id === "opencode-dev-1"), "declared events attributed to the gateway token's agent");
check(fromOpencode.every((e) => typeof e.data.declared_agent_id === "string" && e.data.declared_agent_id.startsWith("opencode/")), "claimed OpenCode agent kept as declared_agent_id");
check(fromOpencode.every((e) => e.data.via.version === version), "via carries the OpenCode version");
const calls = fromOpencode.filter((e) => e.kind === "mcp.call");
const results = fromOpencode.filter((e) => e.kind === "mcp.result");
check(
  new Set(calls.map((e) => e.data.call_id)).size === calls.length && calls.every((c) => results.some((r) => r.data.call_id === c.data.call_id)),
  "each declared mcp.call has its mcp.result",
);
check(tools("bash").length >= 4 && tools("read").length >= 4, "shell and file tools declared");
check(fromOpencode.some((e) => e.data.server === "fakemcp" && e.data.tool === "lookup"), "MCP tool declared with its server");
check(tools("task").length === 2 && tools("bash").some((e) => e.data.parent_session_id), "subagent tool calls declared with the parent session");
check(tools("read").some((e) => e.kind === "mcp.result" && e.data.error === "tool_error"), "failed tool declared with error");
check(
  fromOpencode.some((e) => e.kind === "approval.requested") && fromOpencode.some((e) => e.kind === "approval.decided" && e.data.decision === "rejected"),
  "permission prompt declared as approval.requested / approval.decided",
);
const writes = tools("write");
check(
  writes.length === 2 && writes[0].kind === "mcp.call" && writes[0].data.declared_before_call === true,
  "strict mode: the accepted call was declared before it ran; the blocked one was not recorded",
);
const observed = events.filter((e) => e.kind.startsWith("llm.") && e.data?.source !== "declared");
check(observed.length >= 10, `the gateway recorded the model calls it proxied (${observed.length} llm.* events)`);
check(observed.every((e) => e.agent.id === "opencode-dev-1"), "observed model calls attributed to the same agent");

if (!args.keep) rmSync(work, { recursive: true, force: true });
console.log("all checks passed");
process.exit(0);
