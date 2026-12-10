# Windows minifilter driver (`undenia-filter`)

> **Status: optional, not shipped.** Released Windows installers do not contain this driver: a production-signed kernel driver needs an EV code signing certificate and Microsoft attestation signing, which the project does not have yet (decision of 2026-12-10). The sensor runs with ETW alone (capture mode `etw`, see [`../windows`](../windows/README.md#capture-modes)). The driver stays in the repository and is built, analyzed and **test-signed** in CI so that it keeps up with the service; it can be installed on test machines only, as described in [Development: test signing](#development-test-signing).

Part of the [Undenia sensor](../README.md). A file system minifilter, written in C with the Windows Driver Kit (WDK), that keeps other processes from tampering with the sensor. It complements the access control lists set by the service (see [`../windows`](../windows/README.md)): ACLs stop a standard user; the driver also stops a process running as administrator.

## What it protects

| Target | Protection | Notification |
| --- | --- | --- |
| Files and directories under the protected prefixes (configuration, state, keys, local buffer, binaries) | No write, overwrite, supersede, delete, rename, hard link, file creation, truncation, attribute or security change by any process other than the connected service | Every denied attempt |
| The service process (`undenia-sensor.exe`) | Handles opened or duplicated by other processes lose terminate, suspend/resume, thread creation, memory write/operation, handle duplication, set-information, `WRITE_DAC` and `WRITE_OWNER` | Attempts to terminate, suspend, write memory or create a thread |
| Registry keys `Services\UndeniaSensor` and `Services\UndeniaFilter` (every control set) | No value set or delete, key delete or rename, security change | Every denied attempt |
| The driver itself | Cannot be unloaded or detached on request (`FLTFL_REGISTRATION_DO_NOT_SUPPORT_SERVICE_STOP`, `fltmc unload`/`detach` refused); its service key is protected | — |

Exempt: kernel-mode requests, the connected service, and **maintenance mode**. The service enters maintenance mode only when the Service Control Manager asks it to stop (an administrator or the installer during an upgrade). A crash or a system shutdown leaves protection on. Maintenance ends when the service connects again. Every stop is recorded in the evidence chain (`sensor.stopped` with its reason) and in the event log.

Read-only access is never filtered. Notifications are reported for **any** process, agent or not: the service records them as `sensor.tamper` events (or `file.*` events attributed to the agent, when the process belongs to one) and in the Application event log (event 1200).

## Design

```
src/driver.c    DriverEntry, registration, unload (refused unless mandatory), volume attach (local NTFS, ReFS, FAT, exFAT)
src/file.c      IRP_MJ_CREATE, IRP_MJ_SET_INFORMATION, IRP_MJ_SET_SECURITY
src/process.c   ObRegisterCallbacks on process handles
src/registry.c  CmRegisterCallbackEx on the service keys
src/port.c      FltCreateCommunicationPort (SYSTEM-only descriptor, 1 connection, image check), commands
src/notify.c    Asynchronous, bounded notifications (generic work items, 100 ms send timeout)
src/config.c    Protected path list, registry parameters, exemptions
inc/undenia_protocol.h  Messages shared with the service (mirrored in sensor/windows/src/driver_proto.rs)
```

Rules followed throughout:

- SAL annotations on every function, `_IRQL_requires_max_` on everything that can be called at raised IRQL, `PAGED_CODE()` and `alloc_text(PAGE)` for pageable code;
- all configuration is behind one push lock; no message is sent and no allocation is made while holding it;
- user buffers (commands) are probed and copied under `__try`, then validated on the copy only (no double fetch); every length is bounded;
- every reference (`FltGetFileNameInformation`, `ObReferenceObjectByHandle`, `CmCallbackGetKeyObjectIDEx`, `SeLocateProcessImageName`, pool) is released on every path;
- notifications never block the caller: at most 64 are in flight, the rest are counted and dropped; protection never depends on delivery;
- cleanup order on (mandatory) unload: stop callbacks, close the port, wait for queued work items, unregister the filter, free configuration.

### Parameters

`HKLM\SYSTEM\CurrentControlSet\Services\UndeniaFilter\Parameters` (protected by the driver itself):

| Value | Type | Written by | Meaning |
| --- | --- | --- | --- |
| `ProtectedPaths` | `REG_MULTI_SZ` | the service, at each start | NT path prefixes (`\Device\HarddiskVolume3\ProgramData\Undenia\`). Read at boot so that protection starts before the service. |
| `ServiceImagePath` | `REG_SZ` | the installer | Win32 path of `undenia-sensor.exe`. Only a process running this image (and as SYSTEM, by the port's descriptor) may connect. Without it, release builds refuse every connection. |

## Building

Requirements: Visual Studio 2022 with the *Desktop development with C++* workload, the Windows 11 SDK and the matching **Windows Driver Kit** (WDK). Minimum target: Windows 10 version 2004 (the driver uses `ExAllocatePool2`).

```powershell
msbuild sensor\windows-driver\undenia-filter.vcxproj /p:Configuration=Release /p:Platform=x64
# development build that can be unloaded with `fltmc unload UndeniaFilter`:
msbuild sensor\windows-driver\undenia-filter.vcxproj /p:Configuration=Debug /p:Platform=x64 /p:UndeniaDevUnloadable=true
```

The project enables warning level 4 as errors, Code Analysis with the WDK *Driver Must-Fix* rules, Control Flow Guard, Spectre mitigations and `/INTEGRITYCHECK` (required by `ObRegisterCallbacks`). `Inf2Cat` produces `undenia-filter.cat`.

## Signing

### Development: test signing

CI builds the driver for x64 and ARM64 with Code Analysis, verifies the INF, runs the CodeQL driver queries, then test-signs the `.sys` and `.cat` with a throwaway certificate created for the job and verifies both signatures (`signtool verify /pa`, and `/c` against the catalog). The resulting `undenia-filter-<arch>-testsigned` artifacts are for test machines only.

To install a test-signed build next to an installed sensor (test machine with test signing on, elevated PowerShell):

```powershell
./sensor/windows-driver/dev/install-test-driver.ps1 -DriverDir x64\Release\undenia-filter
./sensor/windows-driver/dev/install-test-driver.ps1 -Uninstall   # effective after a reboot
```

The script refuses to run unless `testsigning` is on, writes `Parameters\ServiceImagePath`, adds the package with `pnputil`, loads the filter and restarts the service, which then reports capture mode `etw+minifilter`. The MSI has no option to install the driver.

Manual steps, to build and sign with your own test certificate:

```powershell
# once, on the test machine (disables Secure Boot enforcement of driver signatures; test machines only)
bcdedit /set testsigning on
# create a test certificate (never use it outside test machines; never commit it)
$cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject "CN=Undenia Test Driver" -CertStoreLocation Cert:\CurrentUser\My
Export-Certificate -Cert $cert -FilePath undenia-test.cer
certutil -addstore Root undenia-test.cer
certutil -addstore TrustedPublisher undenia-test.cer
msbuild ... /p:UNDENIA_TEST_CERT=$($cert.Thumbprint)
pnputil /add-driver x64\Release\undenia-filter\undenia-filter.inf /install
fltmc load UndeniaFilter      # or reboot
fltmc filters                 # check: UndeniaFilter, altitude 385100
```

### Release: Microsoft attestation signing (later)

Windows 10 and 11 load only kernel drivers signed by Microsoft. The procedure, to run in the protected `release-signing` pipeline, never on developer machines:

1. Company registration in the **Windows Hardware Developer Program** (Partner Center) with an **EV code signing certificate** (hardware token or cloud HSM).
2. Build the release driver reproducibly; package `undenia-filter.sys`, `.inf`, `.cat`, `.pdb` into a `.cab` (`makecab /f undenia-filter.ddf`).
3. Sign the `.cab` with the EV certificate (`signtool sign /fd sha256 /tr <RFC 3161 TSA> /td sha256 ...`).
4. Submit it in Partner Center → *Hardware* → *Submit new hardware* → *Attestation signing* (or the Hardware Submission API), for Windows 10 and 11 x64 and ARM64.
5. Download the Microsoft-signed package, verify the signature (`signtool verify /kp /v`), and only then add it back to the MSI (it is not packaged today: [`packaging/msi/check-no-driver.ps1`](../../packaging/msi/check-no-driver.ps1) fails the build and the release if it is).

Attestation-signed drivers are for Windows 10/11 clients; Windows Server requires an HLK-tested (WHQL) submission. Also request an **official altitude** from Microsoft (fsfcomm@microsoft.com, *FSFilter Security Enhancer* group) before any public release: `385100` is provisional and could collide with another product.

Protected Process Light for the service (anti-malware PPL) needs the driver to be an ELAM driver and membership in the Microsoft Virus Initiative; it is not planned for now.

## Verification

Run on a dedicated test VM:

- **Driver Verifier**: `verifier /standard /driver undenia-filter.sys`, plus `/flags 0x209BB` (I/O verification, IRQL checking, pool tracking, deadlock detection) and **Filter Verifier** (`verifier /volatile /adddriver undenia-filter.sys /flags 0x8` on recent builds, or enable *Filter Manager verification* in the GUI). Reboot, then exercise: protected and unprotected writes, renames, deletes, `taskkill /f` of the service, registry edits, service stop/start, upgrade.
- **Static Driver Verifier** (SDV): `msbuild undenia-filter.vcxproj /t:sdv /p:Inputs="/check:*" /p:Configuration=Release /p:Platform=x64`. SDV is deprecated in recent WDKs in favour of CodeQL; keep it while available.
- **CodeQL for drivers**: the *Windows driver* query suite from `microsoft/Windows-Driver-Developer-Supplemental-Tools` (`windows_driver_recommended.qls`), the one required by the Windows Hardware Compatibility Program. It runs in CI ([`.github/workflows/sensor-windows.yml`](../../.github/workflows/sensor-windows.yml)), together with the WDK build and Code Analysis.
- **Driver tests in HLK** (*Filter.Driver* tests) before a WHQL submission.

## Limits

- An administrator can still defeat the driver: boot without it (safe mode, another OS, offline disk edit), load a vulnerable driver, or uninstall the product through the installer (which stops the service first and is recorded). The driver raises the cost and makes tampering visible; it does not make an administrator powerless. Heartbeat gaps are visible on the platform.
- Hive-level registry operations (`RegRestoreKey`, `RegReplaceKey`) and raw volume writes are not filtered.
- Opens through short (8.3) names are resolved by normalized name lookup; if normalization fails, the opened name is used.
- If the service hangs on stop, `services.exe` cannot terminate it (terminate rights are stripped): it stops at the next reboot.
- Network volumes are not protected (the sensor does not store anything there).
