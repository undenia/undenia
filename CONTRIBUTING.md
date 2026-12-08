# Contributing to Undenia

Thank you for helping make AI agents accountable. This guide explains how to propose changes.

## Ground rules

- Be kind and assume good faith. Our [Code of Conduct](CODE_OF_CONDUCT.md) applies everywhere.
- Security vulnerabilities go to contact@undenia.com, never to public issues. See [SECURITY.md](SECURITY.md).
- Anything that changes the event format, the cryptography or the trust model needs a design proposal first (see below).

## Developer Certificate of Origin (DCO)

Every commit must be signed off. By signing off you certify the [Developer Certificate of Origin 1.1](https://developercertificate.org/): you wrote the change or have the right to submit it under the Apache 2.0 license.

```bash
git commit -s -m "sensor: add file rename events on Linux"
```

This adds a line like `Signed-off-by: Jane Doe <jane@example.com>` to the commit message. A check on every pull request rejects commits without it. To fix a branch: `git rebase --signoff main`.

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
5. A maintainer listed in [CODEOWNERS](.github/CODEOWNERS) for that path reviews it. Changes to `sensor/`, `spec/` and `verifier/` need a maintainer's approval, and two approvals once the project has two maintainers.

### Commit messages

Use the component as a prefix and the imperative mood:

```
sensor/linux: capture renameat2 events
spec: add sequence gap event
docs: explain offline verification
```

### Toolchains

| Component | Toolchain |
| --- | --- |
| Rust crates (`sensor`, `gateway`, `verifier`, `community-server`) | Rust stable, `cargo fmt`, `cargo clippy -- -D warnings`, `cargo test` |
| Linux eBPF programs | Aya, kernel 5.8 or newer for tests |
| Windows driver | Windows Driver Kit, Visual Studio |
| macOS extension | Xcode, Swift |
| Python SDK | Python 3.10+, `uv`, `ruff`, `pytest` |
| TypeScript SDK | Node 20+, `pnpm`, `eslint`, `vitest` |
| Docs | Starlight (Astro), English, French and Spanish |

## Design proposals

Significant changes start as a proposal in [`design/`](design/): copy `design/0000-template.md`, open a pull request, and discuss it in public. A proposal is accepted when maintainers approve and merge it.

## Releases

Releases follow [Semantic Versioning](https://semver.org/) and are recorded in [CHANGELOG.md](CHANGELOG.md). Release artifacts are built reproducibly and signed; see [SECURITY.md](SECURITY.md).
