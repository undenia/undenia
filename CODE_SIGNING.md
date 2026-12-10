# Code signing policy

Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by [SignPath Foundation](https://signpath.org).

This policy covers the Windows files that Undenia publishes: the service `undenia-sensor-<version>-x64.exe` and its installer `undenia-sensor-<version>-x64.msi`. They are signed with Authenticode through SignPath, from the [release workflow](.github/workflows/release.yml) of this repository. Every other release file (archives, SBOMs, checksums) is signed with Sigstore Cosign in keyless mode and comes with SLSA provenance, as described in the workflow.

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
| Approvers | Maintainers listed in [MAINTAINERS.md](MAINTAINERS.md) (currently [Michael Marzouk](https://github.com/michaelmarzouk)) | Approve each release: the GitHub `release` environment requires their approval (and a waiting period) before any signing or publishing job runs, and each signing request is approved again in SignPath. |

All members of these roles use multi-factor authentication on GitHub and SignPath. Signing credentials are held as GitHub secrets (`SIGNPATH_API_TOKEN`, `SIGNPATH_ORGANIZATION_ID`) scoped to the release workflow; they are never stored in the repository or shown in logs. The signing step is skipped unless the variable `SIGNPATH_ENABLED` is set to `true`.

## Privacy

The Undenia sensor records what AI agents do on the machine where it is installed and writes signed evidence to a local folder. It sends data to another system only when the person who installs or operates it configures an upload destination (the Undenia platform or a self-hosted community server) in its configuration file. It does not send telemetry. See [SECURITY.md](SECURITY.md) to report a vulnerability.

## Verifying a signature

```powershell
Get-AuthenticodeSignature .\undenia-sensor-<version>-x64.msi | Format-List Status, SignerCertificate
```

The signer is SignPath Foundation. Release files can also be checked with their Cosign bundles and the SLSA provenance attached to each release.
