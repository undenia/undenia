# Security policy

Undenia runs with elevated privileges and handles sensitive data, so we treat
security reports as our top priority.

## Reporting a vulnerability

**Do not open a public issue, discussion or pull request for a vulnerability.**

Report it privately, by either:

1. **GitHub private vulnerability reporting** (preferred):
   [open a draft advisory](https://github.com/undenia/undenia/security/advisories/new).
   The report stays visible only to you and the maintainers, and we can work on
   the fix together in a private fork.
2. **Email**: **contact@undenia.com**, with "Security" in the subject. A PGP key
   will be published here before the first release.

Please include:

- the affected component (sensor, gateway, verifier, SDK, community server,
  installer, specification) and version or commit;
- a description of the issue and its impact;
- steps to reproduce or a proof of concept;
- whether the issue is already public or known to others.

Never include real customer data, credentials or logs from systems you do not
own.

## What happens next

| Step | Target |
| --- | --- |
| Acknowledgement of your report | within 48 hours |
| First assessment (validity, severity with CVSS) | within 7 days |
| Fix for a critical issue | within 30 days |
| Fix for a high-severity issue | within 60 days |
| Fix for other issues | within 90 days |
| Public disclosure | coordinated with you, at most 90 days after the report |

We keep you informed at each step. Once a fix is released we publish a GitHub
Security Advisory, request a CVE where relevant, and credit you unless you
prefer to stay anonymous. If a vulnerability is actively exploited, we may
shorten these delays and publish mitigations first.

## Scope

In scope: everything in this repository, including the evidence format
(`spec/`), the sensors, the gateway, the verifier, the SDKs, the community
server, the installers and the release pipeline.

Especially valuable:

- forging, deleting, reordering or altering evidence without detection;
- making the verifier accept a tampered or incomplete log as intact;
- stopping, blinding or bypassing a sensor from an unprivileged agent;
- privilege escalation through any Undenia component;
- leaks of secrets or personal data captured by Undenia;
- compromise of the build, signing or release process.

Out of scope: vulnerabilities in third-party dependencies that are already
public (report them upstream; we track them with `cargo audit` and Dependabot),
denial of service by volume against a self-hosted instance you operate,
and findings from automated scanners without a demonstrated impact.

The hosted platform is not covered by this repository; report issues with it to
the same address.

## Safe harbor

We will not pursue or support legal action against research conducted in good
faith that:

- respects user privacy and only uses accounts and data you own;
- avoids service disruption and data destruction;
- gives us reasonable time to fix the issue before any disclosure.

## Supported versions

Until 1.0, only the latest release receives security fixes. After 1.0, the
latest minor release of the current major version is supported.

## Supply chain

Every release is built by the public [release workflow](.github/workflows/release.yml):

- binaries are built reproducibly: a second, independent build must produce
  identical bytes before anything is published;
- each archive ships with a CycloneDX SBOM, a `SHA256SUMS` file, a
  [Sigstore](https://www.sigstore.dev/) signature bundle and
  [SLSA](https://slsa.dev/) build provenance;
- signatures are keyless: there is no long-lived signing key to steal; the
  certificate proves the file was produced by this repository's release
  workflow for that tag.

Verify a downloaded archive before installing it:

```bash
VERSION=0.1.1
FILE=undenia-${VERSION}-x86_64-unknown-linux-gnu.tar.gz

# 1. Signature: produced by the release workflow of undenia/undenia for this tag.
cosign verify-blob "$FILE" \
  --bundle "$FILE.sigstore.json" \
  --certificate-identity "https://github.com/undenia/undenia/.github/workflows/release.yml@refs/tags/v${VERSION}" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com

# 2. Provenance: built from this repository at this tag (SLSA level 3).
slsa-verifier verify-artifact "$FILE" \
  --provenance-path "undenia-${VERSION}.intoto.jsonl" \
  --source-uri github.com/undenia/undenia \
  --source-tag "v${VERSION}"
```

Container images (`ghcr.io/undenia/sensor`, `gateway`, `community-server`, from
`v0.1.1`) hold the binaries of the archives. They are signed by the same
workflow, carry their CycloneDX SBOM as an attestation, and their digests are
subjects of the same provenance file:

```bash
cosign verify "ghcr.io/undenia/gateway:${VERSION}" \
  --certificate-identity "https://github.com/undenia/undenia/.github/workflows/release.yml@refs/tags/v${VERSION}" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

Platform installers (MSI, PKG) additionally carry Authenticode and Apple
Developer ID signatures.

Continuous checks on every change: CodeQL, OpenSSF Scorecard, `cargo deny`
(advisories, licenses, sources), daily `cargo audit`, gitleaks secret scanning,
dependency review, and DCO sign-off.
