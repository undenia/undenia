# Mutation testing

The hash chain, the signatures and the verifiers are the part of Undenia that
must never be wrong. Line coverage only says that a test *ran* a line;
mutation testing checks that a test would *fail* if the line were wrong. A
tool changes the code one small way at a time (a `>` becomes `>=`, a `+=`
becomes `-=`, a function returns a default value...) and runs the tests: a
change that no test notices is a *surviving* (missed) mutant, usually a
missing test.

## What runs, and when

| Code | Tool | Configuration |
| --- | --- | --- |
| `spec/rust` (format, chain, checkpoints, signatures, Merkle anchoring, verification), `verifier/cli`, `verifier/wasm` | [cargo-mutants](https://mutants.rs/) | [`.cargo/mutants.toml`](../.cargo/mutants.toml) |
| `sdks/typescript/src/{chain,checkpoint,ed25519,encoding,jcs}.ts` (hashing, envelope, signatures, canonical JSON) | [Stryker](https://stryker-mutator.io/) with the Vitest runner | [`sdks/typescript/stryker.config.json`](../sdks/typescript/stryker.config.json) |

The workflow is [`.github/workflows/mutation.yml`](../.github/workflows/mutation.yml):

- **Weekly** (Monday 04:23 UTC) and **on demand** (`workflow_dispatch`): every
  mutant. The Rust run is split over 8 parallel jobs (`--shard k/8`) and a
  report job adds them up.
- **Pull requests** that touch these paths: only the mutants in the diff
  (`cargo mutants --in-diff`, Stryker `--mutate` on the changed files in
  scope; a change to the tests or the configuration re-runs the whole
  TypeScript scope). The workflow runs beside the normal checks and does not
  slow them down.
- **Threshold**: a score below 80 % (`MUTATION_MIN_SCORE` in the workflow,
  `thresholds.break` in the Stryker configuration) fails the run. The score is
  (caught + timeout) / (caught + timeout + missed); mutants that do not build
  (unviable) are not counted.
- **Report**: the job summary shows the counts and the missed mutants; the
  artifacts `mutation-report-rust` (outcomes of every shard, `missed.txt`,
  `score.json`) and `mutation-report-typescript` (HTML and JSON reports) are
  kept 30 days.

## Running it locally

```sh
cargo install --locked cargo-mutants@27.1.0
cargo mutants --list                                  # what would be tested
cargo mutants -j 2 --re '^spec/rust/src/merkle\.rs'   # one file
git diff origin/main > my.diff && cargo mutants --in-diff my.diff

cd sdks/typescript
# Not in the lock file (see mutation.yml); do not commit the change.
pnpm add -D --save-exact @stryker-mutator/core@10.2.0 @stryker-mutator/vitest-runner@10.2.0
pnpm exec stryker run --mutate src/encoding.ts        # one file
git checkout package.json pnpm-lock.yaml
```

A full Rust run is about 1 000 mutants of a few dozen seconds each: let CI do
it.

## When a mutant survives

1. Write the test that fails on the mutated code. Most survivors are exact
   limits (`>` against `>=`), counters and messages; the tests added for this
   are in [`spec/rust/tests/boundaries.rs`](rust/tests/boundaries.rs),
   [`verifier/cli/tests/cli.rs`](../verifier/cli/tests/cli.rs) and
   [`sdks/typescript/test/mutation.test.ts`](../sdks/typescript/test/mutation.test.ts).
2. If no test can tell the mutant from the original (an *equivalent*
   mutant), or killing it would cost minutes per run, add it to `exclude_re`
   in `.cargo/mutants.toml`, with the reason, and to the table below. Name the
   function and the operator, not the line number.

## Baseline (December 2026)

| Scope | Before | After the new tests |
| --- | --- | --- |
| Rust | 89.3 %: 984 mutants, 801 caught, 6 timeouts, 97 missed, 80 unviable | **100 %**: 961 mutants (26 excluded below), 876 caught, 5 timeouts, 0 missed, 80 unviable |
| TypeScript, hashing and envelope (5 files) | 82.2 %: 1 067 killed or timed out, 231 survived | **96.5 %**: 1 253 killed or timed out, 45 survived |

`sdks/typescript/src/verify.ts` (the TypeScript verifier, 63 % in a first run
with 471 survivors) is not in the threshold yet: its survivors are mostly
diagnostic messages and are tracked as follow-up work.

## Excluded Rust mutants

| Mutant | Why it is excluded |
| --- | --- |
| `\|` → `^` in `Uuid7::from_parts`, `Uuid7::parse`, `der_element` | Equivalent: the operands have no bit in common (version and variant nibbles, hex nibbles, DER length bytes shifted by 8). |
| `>` → `==`, `>=` in `Timestamp::from_unix_nanos` (`y > 9999`) | Unreachable: `u64` nanoseconds end in year 2554. |
| `>` → `==`, `>=` in `der_element` (`n > 3`) | Equivalent: a three-byte DER length is at least 65 536 bytes, more than `MAX_CSR_BYTES`, so the bounds check refuses it anyway. |
| `-` → `/` in the `SAFE` constant of `jcs.rs` | Equivalent: with `SAFE = 2^53`, the integer branch prints `9007199254740992`, exactly what the ECMAScript number formatting prints. |
| `<` → `<=` in `StrictSeed::visit_i64`; `StrictSeed::visit_string`, `visit_unit`, `expecting` | serde_json calls `visit_i64` for negative numbers only and never calls `visit_string`; `expecting` only feeds "invalid type" errors that a seed accepting every JSON type never raises; `Value::default()` is `Null`, what `visit_unit` returns. |
| match guard → `true` in `take_u64` | Defence in depth: every caller rechecks the range (`check_seq`, `check_version`, or `from_seq <= to_seq <= seq`) with the same verdict. |
| match guard → `true` in `take_seq` (keys file) | Defence in depth: the strict JSON parser already refuses integers beyond 2^53-1. |
| `<=` → `>` in `SensorState::mark_signed` (key history pruning) | Equivalent: the pruned entries are never consulted again. Later checks are at or after the accepted checkpoint (a rollback is refused), and the fallback of `finish` only matters for keys missing from the keys file, which can never have been accepted. |
| every operator mutant of `SensorState::push_unsigned`, and its body replaced by `false`; `<=` → `>`, `delete !` and the body replaced by `()` in `SensorState::release_window` | Only observable after `MAX_UNSIGNED_WINDOW` (2^20) unsigned events of one sensor: minutes per mutant in a debug build. The window bounds memory; it can only produce a `limit_reached` finding, never make an export look valid. |

## Known survivors

Rust: none (every remaining mutant is caught or listed above).

TypeScript: 45, all equivalent or defensive code that no test can reach.
Stryker has no exclusion list as precise as cargo-mutants', so they stay in
the score and are listed here.

| File | Survivors | Why |
| --- | --- | --- |
| `ed25519.ts` | 18 | Runtime detection of WebCrypto (`crypto?.subtle`, the probe's `extractable` flag and usages, `if (subtle)`): in Node.js both backends give the same answers. The length check before the backends: both backends refuse wrong lengths on their own. The `catch` blocks: neither backend throws on an invalid point in the current versions. `zip215: false`: differs from ZIP-215 only for mixed-order points, which the small-order guard does not cover; building such vectors is follow-up work. Loop bounds of `hexLe` (out-of-range writes to a typed array are ignored). |
| `chain.ts` | 8 | `instanceof` rethrow guards (nothing else can be thrown there), `truncateUtf8` bounds that return the same string, `defineProperty` `writable`/`configurable` flags. |
| `checkpoint.ts` | 8 | An `instanceof` guard; the `typeof` checks of `verifyKeyRotation` (non-strings are refused by `b64urlDecode` anyway). |
| `encoding.ts` | 4 | Loop bounds that read one element past the end (`undefined`, so no effect), `bits >= 0` (a mask of 0 bits is 0). |
| `jcs.ts` | 7 | An `instanceof` guard, a redundant `c !== undefined`, anchors of the `\u` escape regex on a 4-character slice, the 17-character pre-check (the safe-integer check gives the same verdict), `defineProperty` flags. |
