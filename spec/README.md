# Event and log format

The format shared by every Undenia component: event schemas, the canonical encoding used for hashing, the chain and signature rules, and test vectors that every implementation must pass.

## Layout

- `SPEC.md` — the normative specification
- `rust/` — reference implementation, the `undenia-format` crate
- `vectors/` — test vectors (valid, tampered and incomplete exports, hashes, Merkle proofs, JCS cases); see [vectors/README.md](vectors/README.md)
- `proto/` — Protobuf transport definitions, linted with `buf`
- `schema/` — JSON Schema for exports

## Reference implementation

`undenia-format` implements everything in `SPEC.md`: strict parsing of untrusted lines, RFC 8785 canonical JSON, entry hashes, chain building, Ed25519 checkpoints and key rotation, the streaming export verifier, and RFC 6962 Merkle trees for anchoring. It contains no `unsafe` code.

```toml
[dependencies]
undenia-format = { path = "spec/rust" }
```

Write a chain and sign it:

```rust
use undenia_format::{Agent, ChainWriter, EventDraft, Kind, Timestamp, Uuid7};
use undenia_format::ed25519_dalek::SigningKey;

let mut chain = ChainWriter::new(sensor_id);            // or ChainWriter::resume(sensor_id, next_seq, prev)
let event = chain.append(EventDraft {
    id: Uuid7::from_parts(unix_ms, random_10_bytes),    // randomness from a CSPRNG
    time: Timestamp::from_unix_nanos(now_ns).unwrap(),
    kind: Kind::ProcessExec,
    agent: Agent::new("agent-7f3a", "coding-agent"),
    data,                                               // serde_json::Map, integers only
})?;
let line = event.to_jcs();                              // canonical JSON line
let checkpoint = chain.checkpoint(now, &signing_key)?;  // signs the current head
```

Read and verify:

```rust
use undenia_format::{verify_reader, Line, Status, TrustedKeys, VerifyOptions};

let line = Line::parse(bytes)?;                         // Line::Event or Line::Checkpoint, strictly validated
let report = verify_reader(reader, VerifyOptions { trusted_keys: Some(keys), ..Default::default() })?;
assert_eq!(report.status, Status::Intact);
```

Run the tests (unit, property and vector tests):

```bash
cargo test -p undenia-format
```

Regenerate the vectors after an intentional change (the tests fail if the
committed files differ from the generator):

```bash
cargo test -p undenia-format --test vectors -- --ignored write_vectors
```

Fuzzing: see [rust/fuzz/README.md](rust/fuzz/README.md).

## Notes

Changes here require a design proposal and two maintainer approvals.

Status: draft 3 — see [SPEC.md](SPEC.md).
