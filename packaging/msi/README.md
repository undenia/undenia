# Windows installer (MSI)

Builds `undenia-sensor-<version>-x64.msi` with the [WiX Toolset](https://wixtoolset.org) v5. The MSI installs:

| Item | Where | Notes |
| --- | --- | --- |
| `undenia-sensor.exe` | `%ProgramFiles%\Undenia` | Service `UndeniaSensor`, LocalSystem, delayed automatic start, service SID (unrestricted), restricted privileges, restart on failure (5 s, 5 s, 30 s), preshutdown 30 s, protected service DACL |
| Minifilter `undenia-filter` | driver store, via `pnputil /add-driver … /install`, then `fltmc load` | Started at boot (`SERVICE_SYSTEM_START`) |
| `Parameters\ServiceImagePath` | `HKLM\SYSTEM\CurrentControlSet\Services\UndeniaFilter` | Only this image may connect to the driver; key ACL SYSTEM and Administrators |
| `config.toml` | `%ProgramData%\Undenia` | Installed once, never overwritten; folder ACL SYSTEM and Administrators |
| `state\`, `export\` | `%ProgramData%\Undenia` | SYSTEM full control, Administrators read; keys and buffer get SYSTEM-only ACLs from the service |
| Event source `Undenia Sensor` | Application log | |

No secret is embedded in the package. Platform enrollment material (client certificate and key) is provisioned separately, for example by MDM, into `%ProgramData%\Undenia\state\keys`.

## Build

```powershell
dotnet tool install --global wix --version 5.0.2
wix extension add --global WixToolset.Util.wixext/5.0.2
./packaging/msi/build.ps1 -ServiceDir target\release -DriverDir sensor\windows-driver\x64\Release\undenia-filter -OutDir build\msi -Version 0.1.0
```

The [`sensor-windows`](../../.github/workflows/sensor-windows.yml) workflow builds an **unsigned** MSI on every change. Release builds are signed in the isolated `release-signing` pipeline:

1. the driver package is signed by Microsoft (attestation, see [`sensor/windows-driver`](../../sensor/windows-driver/README.md));
2. `undenia-sensor.exe` and the MSI are Authenticode-signed (EV certificate in a cloud HSM, `signtool sign /fd sha256 /tr <TSA> /td sha256`), with secrets held in a protected GitHub environment;
3. the MSI gets an SBOM, SLSA provenance and a Sigstore signature like every other release artifact.

## Install, upgrade, remove

```powershell
msiexec /i undenia-sensor-0.1.0-x64.msi /qn /l*v install.log
msiexec /x undenia-sensor-0.1.0-x64.msi /qn          # removal; the driver goes away at the next reboot
```

Upgrades stop the service through the Service Control Manager, which puts the driver in maintenance mode so that files and service keys can be replaced, then restart it. A service that is not running cleanly (crashed) keeps protection on: reboot before upgrading.

Configuration, sensor id and keys are kept on removal so that a reinstalled sensor continues its chain. To erase them after removal and a reboot (as an administrator): `Remove-Item -Recurse -Force $env:ProgramData\Undenia`.
