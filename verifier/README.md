# Verifier

Checks a log or an evidence bundle offline, without trusting Undenia: signatures, hash chain, sequence gaps, Merkle inclusion proofs and anchors.

## Layout

- `cli/` — `undenia verify`, built with `clap`
- `wasm/` — the same library compiled to WebAssembly for the public verification page

## Notes

The verifier must stay small, dependency-light and fully reproducible: it is what auditors run.

Status: not started. See the [roadmap](../ROADMAP.md).
