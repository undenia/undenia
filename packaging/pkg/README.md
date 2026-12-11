# macOS package (`.pkg`)

Builds `Undenia-Sensor-<version>.pkg` (published as `undenia-sensor-<version>-macos.pkg`), which installs the **user-space sensor** ([`sensor/macos`](../../sensor/macos/README.md)):

| Path | Content |
| --- | --- |
| `/Library/Application Support/Undenia/bin/undenia-sensor` | universal binary (arm64, x86_64), `0755 root:wheel` |
| `/Library/Application Support/Undenia/bin/uninstall.sh` | removal script |
| `/Library/LaunchDaemons/com.undenia.sensor.plist` | launchd job ([`launchd/`](launchd/com.undenia.sensor.plist)): root, at boot, restarted only after a failure |
| `/Library/Application Support/Undenia/{config.toml,state,export}` | created by `postinstall` when missing (configuration `0644`, `state/` and `export/` `0700`); kept on upgrades |
| `/Library/Logs/Undenia/sensor.log` | daemon log |

The package contains **no system extension**: the Endpoint Security extension is not shipped until Apple grants its entitlement. [`check-no-extension.sh`](check-no-extension.sh) runs on the payload and on the built package, and in the release workflow on every published file; it fails on any `.systemextension` bundle, `SystemExtensions` folder, or binary or property list that requests `com.apple.developer.endpoint-security.client`.

`postinstall` creates the sensor id and keys (`undenia-sensor init`) and starts the job (`launchctl bootstrap system`); `preinstall` stops a running sensor before an upgrade.

No secret is in the package or in this repository.

## Build

```sh
make -C sensor/macos daemon                       # universal binary in sensor/macos/build/daemon
packaging/pkg/build.sh sensor/macos/build/daemon/undenia-sensor 0.1.0 build/pkg
packaging/pkg/check-no-extension.sh build/pkg/Undenia-Sensor-0.1.0.pkg
```

The [`sensor-macos`](../../.github/workflows/sensor-macos.yml) workflow builds the package on every change, checks that a package with a system extension is refused, installs the package on the runner, checks the launchd job, the capture mode (`userspace`) and the health status, uninstalls it and verifies the evidence it wrote.

## Signing and notarization (release workflow)

The [release workflow](../../.github/workflows/release.yml) builds the universal binary from the release archives and the package (`macos-package` job). The `sign-macos` job then, **only when the organization variable `APPLE_SIGNING_ENABLED` is `true`** (absent: skipped, and the unsigned package is published with its Cosign signature), in the `signing` environment (reviewer approval, no wait timer; the 24-hour wait applies to the `publish` job, in the `release` environment):

1. imports the Developer ID identities into a temporary keychain (secrets `APPLE_DEVELOPER_ID_CERT_P12`, base64 of a `.p12` exported with both *Developer ID Application* and *Developer ID Installer*, and `APPLE_DEVELOPER_ID_CERT_PASSWORD`; `APPLE_TEAM_ID` selects the identities);
2. signs the binary with *Developer ID Application*, hardened runtime, secure timestamp and identifier `com.undenia.sensor.daemon` (no entitlement), and checks it;
3. rebuilds the package and signs it with *Developer ID Installer*;
4. notarizes it with an App Store Connect API key (`APPLE_NOTARY_KEY_ID`, `APPLE_NOTARY_ISSUER_ID`, `APPLE_NOTARY_KEY_P8`, the content of the `.p8` file): `xcrun notarytool submit --wait`, then `xcrun stapler staple` and `spctl --assess`;
5. checks again that no extension is packaged, and deletes the keychain and the key files, even on failure.

To enable it: create the six secrets as secrets of the `signing` environment (see [CODE_SIGNING.md](../../CODE_SIGNING.md#github-environments)), then set the variable `APPLE_SIGNING_ENABLED` to `true`.

## Deployment with MDM

Optional profiles in [`sensor/macos/MDM`](../../sensor/macos/MDM) (replace the example Team ID):

- `undenia-background-items.mobileconfig` — keeps the launchd job allowed in the background and non-removable by users;
- `undenia-daemon-pppc.mobileconfig` — Full Disk Access for the signed `undenia-sensor` binary (recommended: FSEvents in protected folders);
- `undenia-settings.mobileconfig` — settings of the Endpoint Security extension (not shipped).

## Remove

`sudo "/Library/Application Support/Undenia/bin/uninstall.sh"`: stops the job (the sensor records `sensor.stopped` and signs its final checkpoint), removes the binary and the job. The data folder is kept.
