# Code signing policy

Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by [SignPath Foundation](https://signpath.org).

This policy covers the Windows files that Undenia publishes: the service `undenia-sensor-<version>-x64.exe` and its installer `undenia-sensor-<version>-x64.msi`. They are signed with Authenticode through SignPath, from the [release workflow](.github/workflows/release.yml) of this repository. Every other release file (archives, SBOMs, checksums) is signed with Sigstore Cosign in keyless mode and comes with SLSA provenance, as described in the workflow.

## GitHub environments

The [release workflow](.github/workflows/release.yml) uses two GitHub environments, configured in the repository settings:

| Environment | Jobs | Protection | Secrets |
| --- | --- | --- | --- |
| `signing` | `sign-windows` (SignPath), `sign-macos` (Developer ID, notarization) | Required reviewers (approvers below), no wait timer, deployments from release tags `v*` only | `SIGNPATH_API_TOKEN`, `SIGNPATH_ORGANIZATION_ID`, `APPLE_TEAM_ID`, `APPLE_DEVELOPER_ID_CERT_P12`, `APPLE_DEVELOPER_ID_CERT_PASSWORD`, `APPLE_NOTARY_KEY_ID`, `APPLE_NOTARY_ISSUER_ID`, `APPLE_NOTARY_KEY_P8` |
| `release` | `publish` (draft release, Cosign signatures) | Required reviewers, 24-hour wait timer | none |

The signing secrets are environment secrets of `signing`, so no other job or workflow can read them. A release is approved once for signing and once for publishing, and waits 24 hours only once, before publishing.

## What is signed

- Only files built by the GitHub-hosted CI of this repository, from the `main` branch or from a release tag `vX.Y.Z` that points to a commit on `main`, are submitted for signing. Builds from forks, pull requests, other branches or a developer's machine are never signed.
- SignPath verifies the origin of each signing request: the GitHub workflow run, the repository, the commit and the branch or tag, and that every job ran on a GitHub-hosted runner.
- Only user-mode files built from the source in this repository are signed. Third-party binaries are not signed with this certificate.
- The `undenia-filter` kernel driver (`sensor/windows-driver`) is **not** signed through SignPath and is not published. Kernel drivers need a certificate on an EV-validated identity and Microsoft signing; until then, the driver is only built and test-signed in CI with a throwaway certificate, for development.

## Roles

| Role | Who | Responsibilities |
| --- | --- | --- |
| Authors (committers) | Contributors to [undenia/undenia](https://github.com/undenia/undenia), see the commit history | Write changes and open pull requests. Every commit carries a DCO sign-off ([CONTRIBUTING.md](CONTRIBUTING.md)). |
| Reviewers | Maintainers and reviewers listed in [MAINTAINERS.md](MAINTAINERS.md), per [GOVERNANCE.md](GOVERNANCE.md) | Review every pull request before it is merged into `main`; changes to workflows, signing configuration and release scripts need a maintainer's review. |
| Approvers | Maintainers listed in [MAINTAINERS.md](MAINTAINERS.md) (currently [Michael Marzouk](https://github.com/michaelmarzouk)) | Approve each release twice: the GitHub `signing` environment requires their approval, without a waiting period, before the signing jobs run, and the GitHub `release` environment requires it again, after a 24-hour waiting period, before the publishing job runs. Each SignPath signing request is also approved in SignPath. |

All members of these roles use multi-factor authentication on GitHub and SignPath. Signing credentials are held as secrets of the GitHub `signing` environment (`SIGNPATH_API_TOKEN`, `SIGNPATH_ORGANIZATION_ID`), readable only by the signing jobs of the release workflow once approved; they are never stored in the repository or shown in logs. The signing step is skipped unless the variable `SIGNPATH_ENABLED` is set to `true`.

## macOS (Developer ID)

The macOS package `undenia-sensor-<version>-macos.pkg` installs the user-space sensor only (one universal binary and its launchd job); it contains no system extension and requests no restricted entitlement. It is signed with Undenia's Apple **Developer ID** certificates (*Developer ID Application* for the binary, with the hardened runtime and a secure timestamp; *Developer ID Installer* for the package), notarized by Apple with `xcrun notarytool` and stapled, in the `sign-macos` job of the [release workflow](.github/workflows/release.yml):

- the job runs only for a release tag, in the `signing` environment (reviewer approval, no waiting period; the 24-hour wait applies before publishing, in the `release` environment), and only when the organization variable `APPLE_SIGNING_ENABLED` is `true`; otherwise it is skipped and the package is published unsigned, with its Cosign signature;
- the credentials are secrets of the GitHub `signing` environment: `APPLE_TEAM_ID`, `APPLE_DEVELOPER_ID_CERT_P12` (base64 of a `.p12` holding both Developer ID identities), `APPLE_DEVELOPER_ID_CERT_PASSWORD`, `APPLE_NOTARY_KEY_ID`, `APPLE_NOTARY_ISSUER_ID`, `APPLE_NOTARY_KEY_P8` (App Store Connect API key, *Developer* role). They are written only to a temporary keychain and to files under the runner's temporary folder, deleted at the end of the job, and never shown in logs;
- a check fails the release if a `.systemextension` bundle, or a file requesting `com.apple.developer.endpoint-security.client`, is in any published file.

The Endpoint Security system extension (`sensor/macos`) is not signed or published until Apple grants that entitlement.

Check a package:

```sh
pkgutil --check-signature undenia-sensor-<version>-macos.pkg
spctl --assess --type install --verbose=2 undenia-sensor-<version>-macos.pkg
xcrun stapler validate undenia-sensor-<version>-macos.pkg
```

## Privacy

The Undenia sensor records what AI agents do on the machine where it is installed and writes signed evidence to a local folder. It sends data to another system only when the person who installs or operates it configures an upload destination (the Undenia platform or a self-hosted community server) in its configuration file. It does not send telemetry. See [SECURITY.md](SECURITY.md) to report a vulnerability.

## Verifying a signature

```powershell
Get-AuthenticodeSignature .\undenia-sensor-<version>-x64.msi | Format-List Status, SignerCertificate
```

The signer is SignPath Foundation. Release files can also be checked with their Cosign bundles and the SLSA provenance attached to each release.
