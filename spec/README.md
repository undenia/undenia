# Event and log format

The format shared by every Undenia component: event schemas, the canonical encoding used for hashing, the chain and signature rules, and test vectors that every implementation must pass.

## Layout

- `proto/` — Protobuf definitions, linted with `buf`
- `schema/` — JSON Schema for exports
- `vectors/` — test vectors (valid chains, tampered chains)
- `SPEC.md` — the normative specification

## Notes

Changes here require a design proposal and two maintainer approvals.

Status: not started. See the [roadmap](../ROADMAP.md).
