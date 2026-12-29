---
title: Installation
description: Install the Undenia sensor on Windows, macOS, Linux or Kubernetes.
---

:::caution[Early release]
Download the files from [GitHub Releases](https://github.com/undenia/undenia/releases/latest) and [check their signature](https://github.com/undenia/undenia/blob/main/SECURITY.md#supply-chain). The Windows and macOS packages are not signed with a publisher certificate yet, so the system shows a warning. On Linux, use version 0.1.2 or later: the 0.1.0 sensor does not start, and the 0.1.1 sensor stops right after its start on kernels before 6.4, such as those of Ubuntu 22.04 and Debian 12.
:::

The sensor runs as a system service. It needs administrator rights to observe the operating system; your agents do not.

| Platform | Package | Command |
| --- | --- | --- |
| Windows 10 and 11 (x64) | MSI | Run `undenia-sensor-<version>-x64.msi` |
| macOS 13 or later | PKG | `sudo installer -pkg undenia-sensor-<version>-macos.pkg -target /` |
| Linux (kernel 5.8 and glibc 2.34 or later) | DEB, RPM | `sudo apt install ./undenia-sensor_<version>-1_amd64.deb` or `sudo dnf install ./undenia-sensor-<version>-1.x86_64.rpm` |
| Kubernetes | Helm chart | `helm install undenia undenia/sensor` (see [Kubernetes](/en/guides/kubernetes/)) |

## Run your agents without administrator rights

The sensor protects itself against being stopped, uninstalled or reconfigured by a user who is not an administrator. If an agent runs **with** administrator rights, it could stop the sensor. Undenia records a stop, or shows it as missing heartbeats when the sensor is killed, but cannot prevent it: the safest setup is a dedicated, unprivileged account for each agent.

## Windows

The MSI installs the sensor as a Windows service. It installs no kernel driver: on Windows, the sensor observes agents with Event Tracing for Windows (ETW), and each health report of the sensor states this capture mode (`capture_mode: etw`).

| What happens | Windows sensor |
| --- | --- |
| Processes started and ended by an agent, with their command line | Recorded |
| Files opened, written, deleted or renamed by an agent | Recorded, after the fact |
| Network connections of an agent | Recorded |
| Model, MCP and approval events sent by the SDKs | Recorded |
| An agent changing the sensor's files, configuration or keys | Recorded, not prevented |
| Another program (for example an administrator's shell) changing the sensor's files | Not recorded |
| An administrator stopping or killing the sensor | Not prevented. A stop is recorded; a killed sensor shows up as missing heartbeats |

Windows access rights keep a user without administrator rights from stopping, reconfiguring or reading the sensor. They do not stop an administrator.

## macOS

The package installs the sensor as a system service (launchd). It installs **no system extension** and needs no special permission from Apple: on macOS the sensor observes agents **in user space**, by sampling the list of processes (every 500 ms by default) and what they have open. Every health report states this capture mode (`capture_mode: userspace`).

This capture is **partial**, and says so: every event it produces is marked `completeness: best_effort`. The verifier reports it, and the console shows a **Partial capture** badge next to the chain status. The events present are authentic; the absence of an event does not prove that nothing happened.

| What happens | macOS sensor |
| --- | --- |
| Processes started and ended by an agent, with their arguments | Recorded if they live long enough to be sampled; very short processes may be missed |
| Files opened or written by an agent | Only files still open when the sensor samples |
| Files deleted or renamed by an agent | Not recorded |
| Network connections of an agent | Only connections still open when the sensor samples |
| Model, MCP and approval events sent by the SDKs | Recorded |
| An agent changing the sensor's files | Recorded only if seen writing them, not prevented |
| An administrator stopping or killing the sensor | Not prevented. A stop is recorded; a killed sensor shows as missing heartbeats |

Permissions to grant:

- the administrator password at installation;
- keep **Undenia** allowed in *System Settings > General > Login Items & Extensions > Allow in the Background* (an MDM profile can enforce it);
- **Full Disk Access** for `/Library/Application Support/Undenia/bin/undenia-sensor` is recommended (*System Settings > Privacy & Security*): without it, changes in Desktop, Documents, Downloads and other protected folders do not trigger an immediate sample.

A more complete capture, based on Apple's Endpoint Security, is planned for a later version.

## Check the installation

| System | Command |
| --- | --- |
| Linux | `sudo undenia-sensor health` |
| Windows | `sc.exe query UndeniaSensor` |
| macOS | `sudo "/Library/Application Support/Undenia/bin/undenia-sensor" health` |

On Linux and macOS, the command exits with code 0 when the sensor is running. On Windows, the state is `RUNNING`.

Next step: [first run](/en/getting-started/first-run/).
