# Contributing to Undenia

Thank you for helping make AI agents accountable. This guide explains how to propose changes.

## Ground rules

- Be kind and assume good faith. Our [Code of Conduct](CODE_OF_CONDUCT.md) applies everywhere.
- Security vulnerabilities are reported privately through [GitHub private vulnerability reporting](https://github.com/undenia/undenia/security/advisories/new) or to contact@undenia.com, never in public issues. See [SECURITY.md](SECURITY.md).
- Anything that changes the event format, the cryptography or the trust model needs a design proposal first (see below).

## Developer Certificate of Origin (DCO)

Every commit must be signed off. By signing off you certify the [Developer Certificate of Origin 1.1](https://developercertificate.org/): you wrote the change or have the right to submit it under the Apache 2.0 license. Changes to `sensor/linux/ebpf/` are submitted under both Apache-2.0 and GPL-2.0-only, matching that directory's `Apache-2.0 OR GPL-2.0-only` license.

```bash
git commit -s -m "sensor: add file rename events on Linux"
```

This adds a line like `Signed-off-by: Jane Doe <jane@example.com>` to the commit message. A check on every pull request rejects commits without it, or whose sign-off does not match the commit author's email. To fix a branch: `git rebase --signoff main`.

We do not require a Contributor License Agreement.

## Ways to contribute

- **Report a bug** or **request a feature** through the issue templates.
- **Pick an issue** labelled `good first issue` or `help wanted`.
- **Improve the docs** in [`docs/`](docs/).
- **Write detection rules** in the [`rules`](https://github.com/undenia/rules) repository.

## Development workflow

1. Fork the repository and create a branch from `main`.
2. Make your change, with tests. Keep pull requests focused: one logical change per PR.
3. Run the checks for the components you touched (each component README lists its commands).
4. Open a pull request using the template. Link the issue it closes.
5. A maintainer listed in [CODEOWNERS](.github/CODEOWNERS) for that path reviews it. Nothing reaches `main` without a pull request: a maintainer approves and merges every pull request, including those prepared by the maintainers' own tooling. Changes to `sensor/`, `spec/` and `verifier/` need a maintainer's approval, and two approvals once the project has two maintainers.

### Commit messages

Write in English, in the imperative mood, with the component as a prefix:

```
sensor/linux: capture renameat2 events
spec: add sequence gap event
docs: explain offline verification
```

Common prefixes besides component paths: `ci` (workflows), `build` (toolchain,
lint and policy configuration), `deps` (dependency updates), `docs`, `test`.
Keep the subject under 72 characters, explain *why* in the body, and reference
issues with `Closes #123`. Every commit ends with its `Signed-off-by` trailer.

### Source files

- Every source file starts with an SPDX header:
  `// SPDX-License-Identifier: Apache-2.0` (or `#` for scripts and YAML).
  Files in `sensor/linux/ebpf/` use `// SPDX-License-Identifier: Apache-2.0 OR GPL-2.0-only`.
- Rust: edition 2021, `#![forbid(unsafe_code)]` wherever possible; any `unsafe`
  block carries a `// SAFETY:` comment. Errors use `thiserror`; no `unwrap()` or
  `expect()` outside tests.
- Never commit a secret, key, token or personal data, not even in tests: test
  keys are generated at runtime. gitleaks runs on every pull request.
- Formatting follows [`.editorconfig`](.editorconfig) and each language's
  formatter.

### Checks

Every pull request runs these checks; run the relevant ones locally first.

| Check | Workflow | Local command |
| --- | --- | --- |
| Formatting | `rust.yml` | `cargo fmt --all --check` |
| Lints | `rust.yml` | `cargo clippy --workspace --all-targets --all-features -- -D warnings` |
| Tests (Linux, Windows, macOS) | `rust.yml` | `cargo test --workspace --all-features` |
| Coverage (80 % of lines minimum) | `rust.yml` | `cargo llvm-cov --workspace --all-features` |
| Dependency policy | `deny.yml` | `cargo deny check` (see [`deny.toml`](deny.toml)) |
| Known vulnerabilities | `audit.yml` | `cargo audit` |
| Secrets | `gitleaks.yml` | `gitleaks git --config .gitleaks.toml --redact` |
| TypeScript packages | `node.yml` | `pnpm lint && pnpm typecheck && pnpm test` |
| Python packages | `python.yml` | `ruff check . && ruff format --check . && pytest` |
| Workflows | `actionlint.yml` | `actionlint` |
| Sign-off | `dco.yml` | `git log` shows `Signed-off-by` on each commit |

CodeQL, OpenSSF Scorecard and dependency review also run while the repository
is public.

Pull requests that touch the evidence format (`spec/rust`), the verifiers
(`verifier/`) or the hashing and envelope code of `sdks/typescript` also run
mutation testing on their diff (`mutation.yml`, 80 % minimum score). A
surviving mutant means a test is missing: add one, or justify the mutant in
[`.cargo/mutants.toml`](.cargo/mutants.toml). See
[`spec/MUTATION_TESTING.md`](spec/MUTATION_TESTING.md).

### Dependencies

Add a dependency only when it is necessary, maintained and widely used. Its
license must be compatible with Apache-2.0: Apache-2.0, MIT, BSD-2-Clause,
BSD-3-Clause, ISC, Unicode, Zlib, or MPL-2.0 for crates used unmodified. GPL,
AGPL, LGPL, SSPL and BSL are refused. Crates come from crates.io only.
TLS and cryptography use rustls, `ring`/`aws-lc-rs`, `sha2` and `ed25519-dalek`:
no OpenSSL and no custom cryptography.

### Workflows

Changes to `.github/workflows/` follow the same rules as the existing ones:
`permissions: {}` at the top and the minimum per job, actions pinned to a full
commit SHA with the version in a comment, `persist-credentials: false` on
checkout, a `timeout-minutes` on every job, untrusted values passed through
`env:` rather than interpolated in scripts, and never `pull_request_target`.

### Toolchains

| Component | Toolchain |
| --- | --- |
| Rust crates (`sensor`, `gateway`, `verifier`, `community-server`) | Rust stable, pinned by [`rust-toolchain.toml`](rust-toolchain.toml) (rustup installs it automatically) |
| Linux eBPF programs | Aya, kernel 5.8 or newer for tests |
| Windows driver | Windows Driver Kit, Visual Studio |
| macOS user-space sensor | Rust stable (`sensor/macos/core-ffi`); live tests and packaging on macOS 13+ |
| macOS Endpoint Security extension (not shipped) | Xcode, Swift |
| Python SDK | Python 3.11+, `uv`, `ruff`, `pytest` |
| TypeScript SDK and `ui/` | Node 22+, `pnpm`, `eslint`, `vitest` |
| Docs | Starlight site in `docs/` (en, fr, es), versioned and published to docs.undenia.com on every push to `main` and every release (see [`docs/README.md`](docs/README.md)) |

## Design proposals

Significant changes start as a proposal in [`design/`](design/): copy `design/0000-template.md`, open a pull request, and discuss it in public. A proposal is accepted when maintainers approve and merge it.

## Releases

Releases follow [Semantic Versioning](https://semver.org/) and are recorded in [CHANGELOG.md](CHANGELOG.md). Release artifacts are built reproducibly and signed; see [SECURITY.md](SECURITY.md).

## Roadmap and user stories

Planned evolutions are GitHub issues labelled `roadmap`, written as user stories with acceptance criteria (template: *User story*). A maintainer validates a story before work starts. Stories labelled `needs: maintainer` depend on an action only the maintainers can take (accounts, certificates, legal); the code work is still open to contributors once that action is done. Comment on the issue before you start.
