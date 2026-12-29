# Windows installer (MSI)

Builds `undenia-sensor-<version>-x64.msi` with the [WiX Toolset](https://wixtoolset.org) v5. The MSI contains **user-mode files only**: it does not install the `undenia-filter` minifilter driver, which is not shipped until it can be production-signed (EV certificate and Microsoft attestation). The service runs with ETW alone (capture mode `etw`, see [`sensor/windows`](../../sensor/windows/README.md#capture-modes)). [`check-no-driver.ps1`](check-no-driver.ps1) fails the build, CI and the release workflow if a `.sys`, `.inf` or `.cat` file, a driver service or a driver installation action ends up in the package.

The MSI installs:

| Item | Where | Notes |
| --- | --- | --- |
| `undenia-sensor.exe` | `%ProgramFiles%\Undenia` | Service `UndeniaSensor`, LocalSystem, delayed automatic start, service SID (unrestricted), restricted privileges, restart on failure (5 s, 5 s, 30 s), preshutdown 30 s, protected service DACL |
| `config.toml` | `%ProgramData%\Undenia` | Installed once, never overwritten; folder ACL SYSTEM and Administrators |
| `state\`, `export\` | `%ProgramData%\Undenia` | SYSTEM full control, Administrators read; keys and buffer get SYSTEM-only ACLs from the service |
| Event source `Undenia Sensor` | Application log | |

No secret is embedded in the package. After installation, `undenia-sensor.exe enroll` obtains the client certificate with a single-use token (see [`sensor/windows`](../../sensor/windows/README.md#enrollment)); a certificate can also be provisioned separately, for example by MDM. [`test-enroll.ps1`](test-enroll.ps1) installs the MSI in CI and enrols through the running service.

## Build

```powershell
dotnet tool install --global wix --version 5.0.2
wix extension add --global WixToolset.Util.wixext/5.0.2
./packaging/msi/build.ps1 -ServiceDir target\release -OutDir build\msi -Version 0.1.0
```

The [`sensor-windows`](../../.github/workflows/sensor-windows.yml) workflow builds an **unsigned** MSI on every change. The [release workflow](../../.github/workflows/release.yml) builds the MSI from the release archive of `undenia-sensor.exe`, then:

1. when SignPath is enabled (variable `SIGNPATH_ENABLED = true`), in the `sign-windows` job and the `signing` environment (reviewer approval, no wait timer; secrets `SIGNPATH_API_TOKEN` and `SIGNPATH_ORGANIZATION_ID` of that environment), submits `undenia-sensor-<version>-x64.exe` and the MSI to SignPath, which signs the service inside the MSI and then the MSI itself (Authenticode; artifact configuration in [`../signpath/windows.xml`](../signpath/windows.xml), policy in [CODE_SIGNING.md](../../CODE_SIGNING.md)); otherwise the files are published unsigned;
2. publishes them, in the `publish` job and the `release` environment (reviewer approval and a 24-hour wait timer), with SHA-256 checksums, Sigstore Cosign bundles and SLSA provenance, like every other release file.

## Install, upgrade, remove

```powershell
msiexec /i undenia-sensor-0.1.0-x64.msi /qn /l*v install.log
msiexec /x undenia-sensor-0.1.0-x64.msi /qn          # removal
```

Upgrades stop the service through the Service Control Manager, replace the files and restart it.

Configuration, sensor id and keys are kept on removal so that a reinstalled sensor continues its chain. To erase them after removal and a reboot (as an administrator): `Remove-Item -Recurse -Force $env:ProgramData\Undenia`.
