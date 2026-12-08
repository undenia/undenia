# macOS package (`.pkg`)

Builds `Undenia-Sensor-<version>.pkg`, which installs `Undenia.app` (host app with the embedded Endpoint Security system extension) in `/Applications`, creates `/Library/Application Support/Undenia` (configuration `0644`, `state/` and `export/` `0700`, owned by root) and asks the system to activate the extension in the console user's session.

No secret is in the package or in this repository: the signing identities, provisioning profiles and notarization credentials come from the release-signing environment.

## Build

```sh
# 1. Rust core (universal static library) and app bundle
make -C sensor/macos rust project
xcodebuild -project sensor/macos/Undenia.xcodeproj -scheme Undenia -configuration Release \
    -archivePath build/Undenia.xcarchive archive
xcodebuild -exportArchive -archivePath build/Undenia.xcarchive -exportPath build/app \
    -exportOptionsPlist <export options: method developer-id>
# 2. Package
UNDENIA_INSTALLER_IDENTITY="Developer ID Installer: <name> (<TEAMID>)" \
    packaging/pkg/build.sh build/app/Undenia.app 0.1.0 build/pkg
```

The [`sensor-macos`](../../.github/workflows/sensor-macos.yml) workflow builds and tests the Swift package and the Rust library, and builds an unsigned app bundle; signed packages come from the release pipeline.

## Signing and notarization (release pipeline)

1. **Entitlements** (requested once from Apple): `com.apple.developer.endpoint-security.client` for the extension, `com.apple.developer.system-extension.install` for the app. Both must be in **Developer ID provisioning profiles** embedded in each bundle.
2. **Sign** the extension, then the app, with *Developer ID Application*, hardened runtime and a secure timestamp (`xcodebuild` does it with `CODE_SIGN_STYLE=Manual`, `DEVELOPMENT_TEAM`, the profiles and `OTHER_CODE_SIGN_FLAGS=--timestamp`).
3. **Sign** the package with *Developer ID Installer* (`UNDENIA_INSTALLER_IDENTITY`).
4. **Notarize** with an App Store Connect API key stored in the protected GitHub environment, never in the repository:
   ```sh
   xcrun notarytool submit build/pkg/Undenia-Sensor-0.1.0.pkg \
       --key "$ASC_KEY_PATH" --key-id "$ASC_KEY_ID" --issuer "$ASC_ISSUER_ID" --wait
   xcrun stapler staple build/pkg/Undenia-Sensor-0.1.0.pkg
   spctl --assess --type install -vv build/pkg/Undenia-Sensor-0.1.0.pkg
   ```
5. Publish with the SBOM, SLSA provenance and Sigstore signature like other release artifacts.

## Deployment with MDM

Deploy the profiles of [`sensor/macos/MDM`](../../sensor/macos/MDM) **before** the package: system extension policy (silent approval, non-removable), PPPC (Full Disk Access for the extension) and the optional settings. Without MDM, the user approves the extension in *System Settings > General > Login Items & Extensions* and grants Full Disk Access.

## Remove

`sudo packaging/pkg/uninstall.sh` (or the copy shipped with your deployment): deactivates the extension through the app, then removes the app. The data folder is kept.
