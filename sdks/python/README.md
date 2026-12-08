# Undenia Python SDK

`undenia` lets AI agent developers:

1. **declare** what their agent does (LLM calls, MCP tool calls, human approvals) to the local Undenia sensor or to the Undenia gateway, without ever sending prompts or payloads in clear;
2. **verify** an Undenia evidence export independently of the Rust verifier: same rules, same finding codes, same JSON report and same exit codes.

It is an independent implementation of the [evidence format](../../spec/SPEC.md): RFC 8785 canonical JSON, SHA-256 hash chain, Ed25519 checkpoints. Its hashes are byte-identical to the reference implementation and to the [TypeScript SDK](../typescript).

Python 3.10 or newer. One runtime dependency: [`cryptography`](https://cryptography.io) for Ed25519.

## Install

```bash
pip install undenia
```

## Verify an export

```bash
undenia-verify-py export.jsonl --keys keys.json
```

| Exit code | Meaning |
| --- | --- |
| 0 | **intact**: every event is present, linked and signed by a key in force |
| 1 | **incomplete**: nothing was forged, but events are unsigned, declared lost, or missing between anchored segments |
| 2 | **tampered**: an event was modified, inserted, reordered or deleted, a signature is invalid or untrusted, or the sensor signed two histories |
| 3 | input error: unreadable file, invalid keys file, empty export, invalid arguments |

`keys.json` holds the sensors' registered public keys and the positions each may sign (SPEC §7): `{"v": 2, "sensors": {"<sensor uuid>": [{"key": "<base64url Ed25519 key>", "from_seq": 0, "until_seq": null}]}}`; a key used outside its period is `retired_key` (tampered). Version 1 files (`{"sensors": {"<uuid>": ["<key>"]}}`) are still read and reported as `pinned_legacy`. Without it, signatures are checked against the keys embedded in the export, which proves that the export is consistent but not who signed it. Auditors should always pass the keys. `--json` prints the `undenia-verify-report/1` report of the reference verifier.

From Python:

```python
from undenia.verify import Status, load_trusted_keys, verify_file

keys = load_trusted_keys(open("keys.json", "rb").read())
report = verify_file("export.jsonl", trusted_keys=keys)
if report.status is not Status.INTACT:
    for finding in report.findings:
        print(finding.severity, finding.line, finding.code, finding.message)
```

The verifier reads one line at a time, rejects lines over 1 MiB without loading them, and keeps bounded state per sensor.

## Declare agent actions

```python
from undenia import Client, trace_llm, trace_tool

client = Client(agent_id="billing-bot", agent_name="Billing bot")

# An LLM call: the request and the response are hashed, never sent.
with trace_llm(client, provider="anthropic", model="claude-x", request=payload) as call:
    reply = llm.messages.create(**payload)
    call.set_response(
        reply.model_dump_json(),
        tokens_in=reply.usage.input_tokens,
        tokens_out=reply.usage.output_tokens,
    )


# An MCP tool: arguments and result are hashed, never sent.
@trace_tool(client, server="filesystem")
def read_file(path: str) -> str: ...


# A human approval.
client.approval_requested(request_id="a-42", action="deploy to production")
client.approval_decided(
    request_id="a-42",
    action="deploy to production",
    approver="alice@example.com",
    decision="approved",
)

client.close()
```

`trace_tool` works with `async` functions too. Any failure inside the SDK is swallowed: tracing never breaks the agent. Errors are counted in `client.stats` and reported to the optional `on_error` callback.

### Where events go

| Endpoint | Transport |
| --- | --- |
| `unix:///run/undenia/sdk.sock` (Linux default), `unix:///var/run/undenia/sdk.sock` (macOS default) | Local sensor, Unix socket, one JSON event per line |
| `pipe://undenia-sdk` (Windows default) | Local sensor, named pipe `\\.\pipe\undenia-sdk` |
| `https://gateway.example.com` | Undenia gateway, `POST /v1/declared`, TLS 1.3 minimum |

Set the endpoint with `Client(endpoint=...)` or `UNDENIA_ENDPOINT`. For the gateway, the bearer token comes from `UNDENIA_TOKEN`, a private CA from `UNDENIA_CA_FILE`, and an mTLS client certificate from `UNDENIA_CLIENT_CERT` / `UNDENIA_CLIENT_KEY`. Credentials embedded in the URL are refused and the token never appears in errors.

`emit()` never blocks: events go to a bounded in-memory queue (`queue_size`, default 1000; when full, the newest event is dropped and counted) and a background thread sends them in batches with timeouts and a bounded number of retries with jittered exponential backoff.

### What leaves the process

Declared events follow SPEC.md §6: large or sensitive content is never placed inline, only its SHA-256. `sanitize_data()` is applied to every event:

- members named `prompt`, `messages`, `body`, `content`, `args`, `arguments`, `result`, `response`, `input`, `output`, `text`, `system`, `headers`, `authorization`, `token`, `password`, `secret`, `api_key`, `cookie`, `completion`, `contents`, `prompts` (any depth, any case) and every `bytes` value become `<name>_sha256` (base64url SHA-256);
- floats become strings, written like RFC 8785 numbers, because the format only allows integers;
- strings over 64 KiB are truncated and `truncated` is set.

Declared events are chained and signed by the sensor or the gateway, never by the agent, and they are marked as declared: they are compared with what the sensor observes, never trusted on their own.

## Lower-level building blocks

```python
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from undenia.chain import ChainWriter, entry_hash
from undenia.checkpoint import sign_checkpoint
from undenia.jcs import canonicalize

writer = ChainWriter()  # new sensor id (UUID v7)
event = writer.append("process.exit", {"pid": 42, "code": 0}, agent_id="agent-1")
key = Ed25519PrivateKey.generate()
checkpoint = sign_checkpoint(key, sensor=writer.sensor, seq=event["seq"], head=writer.head)
canonicalize(event)  # RFC 8785 bytes
entry_hash(event)  # SHA-256("undenia/v1/entry" || 0x00 || JCS)
```

`undenia.jcs.parse()` is a strict parser for untrusted input: it rejects duplicate keys, non-integer numbers, `-0`, integers beyond ±(2^53−1), lone surrogates and nesting deeper than 64 levels.

## Security notes

- Ed25519 verification is strict like `verify_strict` of `ed25519-dalek`: small-order public keys and small-order `R` values are rejected before calling `cryptography`.
- Every base64url value must be canonical (no padding, no non-zero trailing bits), so each value has a single encoding.
- Verifier messages are sanitized: control and bidirectional characters from the export are escaped.

## Development

```bash
uv sync
uv run pytest --cov=undenia
uv run mypy
uv run ruff check . && uv run ruff format --check .
```

`tests/test_spec_vectors.py` runs the normative vectors of [`spec/vectors`](../../spec/vectors) (set `UNDENIA_SPEC_VECTORS` to use another checkout). `tests/test_fixtures.py` checks the cross-SDK fixtures of [`sdks/fixtures`](../fixtures), which this SDK generates.

## License

Apache-2.0. See [LICENSE](LICENSE).
