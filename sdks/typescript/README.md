# Undenia TypeScript SDK

`@undenia/sdk` lets AI agent developers:

1. **declare** what their agent does (LLM calls, MCP tool calls, human approvals) to the local Undenia sensor or to the Undenia gateway, without ever sending prompts or payloads in clear (Node.js);
2. **verify** an Undenia evidence export independently of the Rust verifier, in Node.js or in a browser: same rules, same finding codes, same JSON report and same exit codes.

It is an independent implementation of the [evidence format](../../spec/SPEC.md): RFC 8785 canonical JSON, SHA-256 hash chain, Ed25519 checkpoints. Its hashes are byte-identical to the reference implementation and to the [Python SDK](../python).

ESM and CommonJS, Node.js 20.19 or newer, current browsers. Two runtime dependencies, both audited and dependency-free: [`@noble/hashes`](https://github.com/paulmillr/noble-hashes) (SHA-256) and [`@noble/ed25519`](https://github.com/paulmillr/noble-ed25519) (Ed25519 when WebCrypto lacks it).

## Install

```bash
npm install @undenia/sdk
```

## Verify an export

```bash
npx undenia-verify-js export.jsonl --keys keys.json
```

| Exit code | Meaning |
| --- | --- |
| 0 | **intact**: every event is present, linked and signed by a key in force |
| 1 | **incomplete**: nothing was forged, but events are unsigned, declared lost, or missing between anchored segments |
| 2 | **tampered**: an event was modified, inserted, reordered or deleted, a signature is invalid or untrusted, or the sensor signed two histories |
| 3 | input error: unreadable file, invalid keys file, empty export, invalid arguments |

`keys.json` holds the sensors' registered public keys and the positions each may sign (SPEC §7): `{"v": 2, "sensors": {"<sensor uuid>": [{"key": "<base64url Ed25519 key>", "from_seq": 0, "until_seq": null}]}}`; a key used outside its period is `retired_key` (tampered). Version 1 files (`{"sensors": {"<uuid>": ["<key>"]}}`) are still read and reported as `pinned_legacy`. Without it, signatures are checked against the keys embedded in the export, which proves consistency but not origin. `--json` prints the `undenia-verify-report/1` report of the reference verifier.

In a browser (nothing is uploaded):

```ts
import { loadTrustedKeys, Status, verifyExport } from "@undenia/sdk";

const report = await verifyExport(new Uint8Array(await file.arrayBuffer()), {
  trustedKeys: loadTrustedKeys(keysJsonText),
});
if (report.status !== Status.INTACT) console.table(report.findings);
console.log(JSON.stringify(report)); // undenia-verify-report/1
```

In Node.js, `verifyFile(path, options)` from `@undenia/sdk/node` reads the file line by line and rejects lines over 1 MiB without loading them.

## Declare agent actions (Node.js)

```ts
import { createClient, traceLlm, traceTool } from "@undenia/sdk/node";

const client = createClient({ agentId: "billing-bot", agentName: "Billing bot" });

// An LLM call: request and response are hashed, never sent.
const reply = await traceLlm(client, { provider: "openai", model: "gpt-x", request: payload }, async (call) => {
  const r = await openai.responses.create(payload);
  call.setResponse(JSON.stringify(r), { tokensIn: r.usage.input_tokens, tokensOut: r.usage.output_tokens });
  return r;
});

// An MCP tool: arguments and result are hashed, never sent.
const readFile = traceTool(client, { server: "filesystem", tool: "read_file" }, async (args: { path: string }) => fs.readFile(args.path, "utf8"));

// A human approval.
client.approvalRequested({ requestId: "a-42", action: "deploy to production" });
client.approvalDecided({ requestId: "a-42", action: "deploy to production", approver: "alice@example.com", decision: "approved" });

await client.close();
```

Tracing never breaks the agent: SDK failures are swallowed, counted in `client.stats` and passed to the optional `onError` callback.

### Where events go

| Endpoint | Transport |
| --- | --- |
| `unix:///run/undenia/sdk.sock` (Linux default), `unix:///var/run/undenia/sdk.sock` (macOS default) | Local sensor, Unix socket, one JSON event per line |
| `pipe://undenia-sdk` (Windows default) | Local sensor, named pipe `\\.\pipe\undenia-sdk` |
| `https://gateway.example.com` | Undenia gateway, `POST /v1/declared`, TLS 1.3 minimum |

Set the endpoint with `createClient({ endpoint })` or `UNDENIA_ENDPOINT`. For the gateway, the bearer token comes from `UNDENIA_TOKEN`, a private CA from `UNDENIA_CA_FILE`, an mTLS client certificate from `UNDENIA_CLIENT_CERT` / `UNDENIA_CLIENT_KEY`. Credentials embedded in the URL are refused; the token never appears in errors; redirects are not followed.

`emit()` never blocks: events go to a bounded queue (`queueSize`, default 1000; when full, the newest event is dropped and counted) and are sent in batches with timeouts and a bounded number of retries with jittered exponential backoff. Other runtimes can pass their own `Transport` to `new Client({ transport })`.

### Strict modes: `sendNow()`

Some connectors offer a strict mode, where an action (a tool call, a model call) must not run unless its evidence was accepted first. They use `sendNow()` instead of `emit()`:

```ts
import { createClient, TransportError } from "@undenia/sdk/node";

const client = createClient({ agentId: "billing-bot" });
try {
  await client.sendNow("mcp.call", { server: "billing:local", tool: "refund", call_id: id, args }, { timeoutMs: 2000 });
} catch (e) {
  // Not accepted (refused, unreachable, or too slow): do not run the tool.
  throw new Error("blocked: the evidence could not be recorded", { cause: e });
}
```

`sendNow(kind, data, { timeoutMs, signal })` builds and sanitizes the same envelope as `emit()`, bypasses the queue and makes exactly one attempt, with no retry. It resolves only when the transport accepted the event (written to the sensor's socket or pipe, or answered 2xx by the gateway). It rejects with a `TransportError` when the event is refused (client closed, event too large), when the transport fails, or when there is no answer within `timeoutMs` (default 2,000 ms, `DEFAULT_SEND_NOW_TIMEOUT_MS`); the request is then aborted. A rejection does not prove that the event was not recorded (the answer may have come too late). Events queued earlier by `emit()` are not waited for. `client.stats` counts the outcome as `sent`, `rejected` or `droppedAfterRetries`, like the Python SDK's `send_now()`. Custom transports receive an optional `{ signal }` as second argument of `send()` and should stop when it aborts.

### What leaves the process

`sanitizeData()` is applied to every declared event (SPEC.md §6):

- members named `prompt`, `messages`, `body`, `content`, `args`, `arguments`, `result`, `response`, `input`, `output`, `text`, `system`, `headers`, `authorization`, `token`, `password`, `secret`, `api_key`, `cookie`, `completion`, `contents`, `prompts` (any depth, any case) and every `Uint8Array` become `<name>_sha256` (base64url SHA-256);
- non-integer numbers, and integers beyond ±(2^53−1), become strings written like RFC 8785 numbers. Pass exact big integers as `bigint`;
- strings over 64 KiB are truncated and `truncated` is set.

Declared events are chained and signed by the sensor or the gateway, never by the agent, and are compared with what the sensor observes.

## Lower-level building blocks

```ts
import { ChainWriter, canonicalize, entryHash, signCheckpoint, ed25519RandomSecretKey } from "@undenia/sdk";

const writer = new ChainWriter();
const event = writer.append("process.exit", { pid: 42, code: 0 }, { agentId: "agent-1" });
const secretKey = ed25519RandomSecretKey();
const checkpoint = signCheckpoint(secretKey, { sensor: writer.sensor, seq: event.seq, head: writer.head });
canonicalize(event); // RFC 8785 bytes
entryHash(event);    // SHA-256("undenia/v1/entry" || 0x00 || JCS)
```

`parse()` is a strict JSON parser for untrusted input: unlike `JSON.parse` it rejects duplicate keys, non-integer numbers, `-0`, integers beyond ±(2^53−1), lone surrogates and nesting deeper than 64 levels, and keeps `__proto__` as a plain member.

## Security notes

- Ed25519 verification rejects small-order public keys and small-order `R` values up front, like `verify_strict` of `ed25519-dalek`. It then uses WebCrypto (OpenSSL in Node.js), which applies the cofactorless equation like the reference implementation. Only runtimes without WebCrypto Ed25519 fall back to `@noble/ed25519` (strict RFC 8032 mode).
- Every base64url value must be canonical, so each value has a single encoding.
- Verifier messages are sanitized: control and bidirectional characters from the export are escaped.

## Development

```bash
pnpm install
pnpm check        # typecheck, lint, tests, build
pnpm coverage
```

`test/spec-vectors.test.ts` runs the normative vectors of [`spec/vectors`](../../spec/vectors) (set `UNDENIA_SPEC_VECTORS` to use another checkout) on both Ed25519 backends. `test/fixtures.test.ts` checks the cross-SDK fixtures of [`sdks/fixtures`](../fixtures), generated by the Python SDK.

## License

Apache-2.0. See [LICENSE](LICENSE).
