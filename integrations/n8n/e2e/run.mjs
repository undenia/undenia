#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * End-to-end check of the n8n connector, with a real n8n (`n8n start`) and a
 * real `undenia-gateway`, on loopback only:
 *
 *     fake OpenAI provider ◀── undenia-gateway ◀── n8n AI Agents (OpenAI credential: base URL = gateway)
 *     fake MCP server ◀────────┤    ▲   ▲        ◀── n8n MCP Client Tool (Bearer = gateway token)
 *                              │    │   └──────── n8n OpenTelemetry traces (n8n 2.46+, /v1/otlp/traces)
 *                              │    └─ TLS ◀───── Undenia community node (POST /v1/declared, https)
 *
 * Every model call and MCP tool call of the AI Agents goes through the
 * gateway, which records what it observed, signed with its own key; n8n's
 * own traces add the agents' non-MCP tools (declared); the Undenia node
 * declares a tool call and an approval made outside the AI nodes. SSRF
 * protection is on, with the gateway's address allowed, as the guide says.
 *
 * At the end the gateway journal is exported and checked with
 * `undenia-verify` (Rust), `undenia-verify-py` (Python) and
 * `undenia-verify-js` (TypeScript), and the script asserts that the expected
 * events are there and that no prompt, answer, argument, result, approver
 * e-mail, key or token leaked.
 *
 * Usage (from integrations/n8n, after `cargo build -p undenia-gateway -p undenia-verify`,
 * `pnpm build` here and in sdks/typescript, `uv sync` in sdks/python, and with
 * N8N_BIN pointing at an installed n8n's bin/n8n):
 *
 *     node e2e/run.mjs --bin-dir ../../target/debug [--capture test/fixtures]
 *
 * With `--capture`, the run also writes the test fixtures: the exported
 * events and n8n's run data of each execution (from the external hook
 * `workflow.postExecute`), under `<dir>/n8n-<major>.<minor>/`. The content
 * in them is the synthetic markers of the scenarios; ports, the token and
 * ids that change at each run are replaced.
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

import { contentSha256 } from "@undenia/sdk";

import { ANSWER_TEXT, startFakeProvider } from "../test/support/fake-provider.mjs";
import { MCP_ERROR, MCP_RESULT, startFakeMcp } from "../test/support/fake-mcp.mjs";
import { createInstance, n8nAtLeast, n8nBin, n8nVersion } from "../test/support/n8n.mjs";
import {
  aiWorkflow,
  APPROVER_EMAIL,
  COMMUNITY_ARGS,
  COMMUNITY_RESULT,
  communityWorkflow,
  credentials,
  PROMPT,
  SCENARIOS,
  SYSTEM,
  TOOL_ERROR,
  TOOL_RESULT,
  WF,
} from "../test/support/workflows.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const pkgDir = resolve(here, "..");
const repo = resolve(pkgDir, "..", "..");
const PROVIDER_KEY = "provider-key-TEST-0074";
const AGENT = "n8n-prod-1";

const { values: args } = parseArgs({ options: { "bin-dir": { type: "string" }, keep: { type: "boolean" }, capture: { type: "string" } } });
if (!args["bin-dir"] || !n8nBin()) {
  console.error("usage: N8N_BIN=<n8n>/bin/n8n node e2e/run.mjs --bin-dir <dir with undenia-gateway and undenia-verify>");
  process.exit(3);
}
const gatewayBin = resolve(args["bin-dir"], "undenia-gateway");
const verifyBin = resolve(args["bin-dir"], "undenia-verify");
const version = n8nVersion();
const withOtel = n8nAtLeast(2, 46);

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

/** HTTPS on tlsPort forwarded to plain HTTP on targetPort (a gateway behind a TLS reverse proxy). */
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

const work = mkdtempSync(join(tmpdir(), "undenia-n8n-e2e-"));
console.log(`work directory: ${work}; n8n ${version}`);
check(existsSync(join(pkgDir, "dist", "nodes", "Undenia", "Undenia.node.js")), "community node is built (pnpm build)");

const provider = await startFakeProvider();
const mcp = await startFakeMcp();
const [gwPort, adminPort, tlsPort, n8nPort] = [await freePort(), await freePort(), await freePort(), await freePort()];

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
mcp:
  servers:
    - name: notes
      url: ${mcp.url}
  allowed_hosts: [localhost, 127.0.0.1]
  policy:
    version: 1
    default: allow
recording:
  store_bodies: false
  checkpoint_every_secs: 1
sink:
  kind: none
`,
);
const token = execFileSync(gatewayBin, ["token", "--config", gwCfg, "--agent", AGENT, "--name", "n8n production", "--ttl", "3600"], {
  encoding: "utf8",
  env: gwEnv,
}).trim();

const gwLog = openSync(join(work, "gateway.log"), "w");
const gateway = spawn(gatewayBin, ["serve", "--config", gwCfg], { env: gwEnv, stdio: ["ignore", gwLog, gwLog] });
await waitPort(gwPort);

const gatewayUrl = `http://127.0.0.1:${gwPort}`;
const n8n = createInstance({
  extensions: [join(pkgDir, "dist")],
  env: {
    // The Undenia credential talks HTTPS to the gateway; n8n trusts its CA.
    NODE_EXTRA_CA_CERTS: certFile,
    // SSRF protection on, the gateway's address allowed (see the guide).
    N8N_SSRF_PROTECTION_ENABLED: "true",
    N8N_SSRF_ALLOWED_IP_RANGES: "127.0.0.1/32",
    // n8n's own OpenTelemetry traces to the gateway (n8n 2.46 and later).
    N8N_OTEL_ENABLED: "true",
    N8N_OTEL_EXPORTER_OTLP_ENDPOINT: gatewayUrl,
    N8N_OTEL_EXPORTER_OTLP_TRACING_PATH: "/v1/otlp/traces",
    N8N_OTEL_EXPORTER_OTLP_HEADERS: `Authorization=Bearer ${token}`,
    ...(args.capture ? { EXTERNAL_HOOK_FILES: join(pkgDir, "test", "support", "capture-hook.cjs"), UNDENIA_CAPTURE_DIR: join(work, "capture") } : {}),
  },
});
await n8n.importCredentials(credentials({ gatewayUrl, token, undeniaUrl: `https://127.0.0.1:${tlsPort}` }));
// Strict mode: the node waits until the gateway recorded its events (the background mode is covered by the integration tests).
await n8n.importWorkflows([aiWorkflow({ gatewayUrl }), communityWorkflow({ strict: true })]);
await n8n.activate([WF.ai, WF.community]);
await n8n.start(n8nPort);

const outcomes = {};
for (const s of SCENARIOS) {
  const r = await n8n.webhook(`undenia-${s}`, { question: PROMPT });
  outcomes[s] = r;
  console.log(`scenario ${s}: HTTP ${r.status} in ${r.ms} ms`);
}
for (const s of ["generate", "chat", "tool", "tool-error", "mcp", "mcp-error"]) {
  check(outcomes[s].status === 200 && outcomes[s].text.includes(ANSWER_TEXT), `scenario ${s}: the provider's answer came back through the gateway`);
}
check(outcomes.stream.status === 200 && outcomes.stream.text.includes(ANSWER_TEXT), "scenario stream: the streamed answer came back through the gateway");
check(provider.requests.some((q) => q.body.stream === true), "scenario stream: n8n streamed the model call");
check(outcomes["model-error"].status === 500, "scenario model-error: the provider's failure reached the workflow");
check(provider.requests.some((q) => q.url.endsWith("/chat/completions")) && provider.requests.some((q) => q.url.endsWith("/responses")), "both OpenAI APIs (Responses, Chat Completions) went through the gateway");
check(mcp.calls.length === 2, "the MCP server was reached through the gateway (2 tool calls)");
check(provider.requests.every((q) => q.headers.authorization === `Bearer ${PROVIDER_KEY}`), "only the gateway's provider key reached the provider");
const community = await n8n.webhook("undenia-community");
if (community.status !== 200) console.log(`community: HTTP ${community.status} ${community.text.slice(0, 500)}`);
check(community.status === 200 && JSON.parse(community.text).undenia?.recorded === true, "scenario community: the gateway recorded the Undenia node's events (strict mode)");

await new Promise((r) => setTimeout(r, 6000)); // background delivery, OTLP batch, gateway checkpoint (1 s)
await n8n.stop();
gateway.kill("SIGTERM");
await new Promise((r) => gateway.on("exit", r));
terminator.close();
await provider.close();
await mcp.close();

const exportFile = join(work, "export.jsonl");
writeFileSync(exportFile, execFileSync(gatewayBin, ["export", "--config", gwCfg], { env: gwEnv }));
const identity = JSON.parse(execFileSync(gatewayBin, ["identity", "--config", gwCfg], { env: gwEnv, encoding: "utf8" }));
const keysFile = join(work, "keys.json");
writeFileSync(keysFile, JSON.stringify({ v: 2, sensors: { [identity.sensor]: [{ key: identity.public_key, from_seq: 0, until_seq: null }] } }));

function verify(label, cmd, cmdArgs) {
  try {
    const out = execFileSync(cmd, cmdArgs, { encoding: "utf8" });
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
  prompt: PROMPT,
  "prompt marker": "PROMPT-MARK",
  "system prompt": SYSTEM,
  answer: ANSWER_TEXT,
  "tool argument": "ARG-MARK",
  "tool result": TOOL_RESULT,
  "tool error message": TOOL_ERROR,
  "MCP result": MCP_RESULT,
  "MCP error": MCP_ERROR,
  "community node arguments": COMMUNITY_ARGS,
  "community node result": COMMUNITY_RESULT,
  "approver e-mail": APPROVER_EMAIL,
  "name from the content": "carol",
  "provider key": PROVIDER_KEY,
  "gateway token": token,
};
for (const [label, value] of Object.entries(mustNotLeak)) check(!raw.includes(value), `export does not contain the ${label}`);

const events = raw
  .split("\n")
  .filter(Boolean)
  .map((l) => JSON.parse(l))
  .filter((e) => typeof e.kind === "string");
check(events.every((e) => e.kind.startsWith("sensor.") || e.agent.id === AGENT), "every event is attributed to the gateway token's agent");

// What the gateway observed itself (model API and MCP proxy).
const observed = events.filter((e) => e.data?.source !== "declared" && (e.kind.startsWith("llm.") || e.kind.startsWith("mcp.")));
const proxied = provider.requests.filter((q) => q.method === "POST").length;
const observedRequests = observed.filter((e) => e.kind === "llm.request");
check(observedRequests.length === proxied && observed.filter((e) => e.kind === "llm.response").length === proxied, `the gateway recorded each model call it proxied (${proxied})`);
check(observedRequests.some((e) => e.data.stream === true), "the streamed model call is recorded as a stream");
check(observed.some((e) => e.kind === "llm.response" && e.data.status === 500), "the failed model call is recorded with its status");
const mcpResults = observed.filter((e) => e.kind === "mcp.result");
check(observed.filter((e) => e.kind === "mcp.call").length === 2 && mcpResults.length === 2, "the gateway recorded both MCP tool calls");
check(mcpResults.some((e) => e.data.tool === "search_notes" && e.data.status === "ok") && mcpResults.some((e) => e.data.tool === "delete_notes" && e.data.status === "tool_error"), "MCP results carry their status (ok, tool_error)");

// What the Undenia node declared.
const declared = events.filter((e) => e.data?.source === "declared");
const fromNode = declared.filter((e) => e.data.sdk?.name === "n8n-nodes-undenia");
check(fromNode.map((e) => e.kind).join(",") === "mcp.call,mcp.result,approval.decided", "the Undenia node declared the tool call and the approval");
check(fromNode.every((e) => e.data.declared_agent_id === `n8n-workflow-${WF.community}` && e.data.via?.name === "n8n"), "claimed agent (the workflow) kept as declared_agent_id, via n8n");
check(fromNode[0].data.args_sha256 === contentSha256(COMMUNITY_ARGS) && fromNode[1].data.result_sha256 === contentSha256(COMMUNITY_RESULT), "tool call arguments and result recorded as their SHA-256");
check(fromNode[2].data.approver_sha256 === contentSha256(APPROVER_EMAIL) && fromNode[2].data.approver === "finance-manager", "approver recorded as a hash, role in clear");

// What n8n's own OpenTelemetry traces declared (n8n 2.46 and later).
if (withOtel) {
  const fromOtel = declared.filter((e) => e.data.convention === "gen_ai");
  const tools = fromOtel.filter((e) => e.kind === "mcp.result");
  check(fromOtel.filter((e) => e.kind === "llm.request").length >= 8, `n8n traces declared the model calls (${fromOtel.filter((e) => e.kind === "llm.request").length})`);
  check(tools.some((e) => e.data.tool === "lookup" && !e.data.error), "n8n traces declared the Code tool call");
  check(tools.some((e) => e.data.tool === "broken" && typeof e.data.error === "string"), "n8n traces declared the failed Code tool call with its error class");
  check(fromOtel.every((e) => e.data.via?.name === "n8n" || e.data.otel_scope?.name?.startsWith("n8n")), "traces come from n8n");
} else {
  console.log(`skip n8n OpenTelemetry checks: n8n ${version} has no GenAI span attributes (2.46 and later)`);
}

if (args.capture) {
  const { writeFixtures } = await import("../test/support/capture.mjs");
  const dir = writeFixtures({ out: resolve(args.capture), version, events, captureDir: join(work, "capture"), secrets: [token, PROVIDER_KEY], ports: [gwPort, tlsPort, n8nPort, provider.port, mcp.port] });
  console.log(`fixtures written to ${dir}`);
}

if (!args.keep) rmSync(work, { recursive: true, force: true });
console.log("all checks passed");
process.exit(0);
