---
title: Installation
description: Install the Undenia sensor on Windows, macOS, Linux or Kubernetes.
---

:::note[Draft]
Installers are not published yet.
:::

| Platform | Package | Command |
| --- | --- | --- |
| Windows 10 and 11 | Signed MSI | Run `undenia-setup.msi` |
| macOS 13+ | PKG (notarized once Apple signing is enabled) | `sudo installer -pkg undenia-sensor-<version>-macos.pkg -target /` |
| Linux (kernel 5.8+) | DEB, RPM | `sudo apt install ./undenia-sensor_<version>_amd64.deb` or `sudo dnf install ./undenia-sensor-<version>.x86_64.rpm` |
| Kubernetes | Helm chart | `helm install undenia undenia/sensor` |

The sensor runs as a system service. Run your agents **without** administrator rights, otherwise they could stop the sensor.

## Windows

Windows 10 version 2004 or later and Windows 11, x64. The MSI installs the
`UndeniaSensor` service (LocalSystem), the Application event log source and
the folders under `%ProgramData%\Undenia` with restricted ACLs. It installs
no kernel driver.

```powershell
msiexec /i undenia-sensor-<version>-x64.msi /qn
sc.exe query UndeniaSensor
& "$env:ProgramFiles\Undenia\undenia-sensor.exe" pubkey
```

The sensor observes agents with Event Tracing for Windows (ETW). Every
`sensor.started` and `sensor.health` event states the capture mode,
`capture_mode = "etw"`. What this mode records, and what it does not:

| | Windows sensor (ETW) |
| --- | --- |
| Processes started and ended by agents, with command line and user | Recorded |
| Files opened, written, deleted and renamed by agents | Recorded, after the fact |
| Network connections of agents | Recorded (TCP connects, UDP destinations) |
| Model, MCP and approval events from the SDKs | Recorded (named pipe) |
| An agent changing the sensor's files, configuration or keys | Recorded as `sensor.tamper`, not prevented |
| A process that is not an agent (for example an administrator's shell) changing the sensor's files | Not recorded |
| An administrator stopping or killing the sensor | Not prevented; a stop is recorded, a kill shows as missing heartbeats and a declared gap |

A standard user cannot stop, reconfigure or read the sensor: the service,
its keys and its buffer are protected by Windows ACLs. These do not stop an
administrator, so run agents **without** administrator rights. A kernel
driver that would also block administrators and record tampering by any
process exists in the source tree but is not shipped yet.

Full reference:
[sensor/windows/README.md](https://github.com/undenia/undenia/blob/main/sensor/windows/README.md).

## macOS

macOS 13 or later, Apple silicon and Intel. The package installs the
`undenia-sensor` daemon in `/Library/Application Support/Undenia/bin`, its
launchd job `com.undenia.sensor` (root) and the folders under
`/Library/Application Support/Undenia`, then creates the sensor key and
starts the job. It installs **no system extension** and asks for no
restricted entitlement.

```sh
sudo installer -pkg undenia-sensor-<version>-macos.pkg -target /
sudo "/Library/Application Support/Undenia/bin/undenia-sensor" probe
sudo "/Library/Application Support/Undenia/bin/undenia-sensor" health
```

The sensor observes agents **in user space**: it samples the process table
(libproc, kqueue) and watches the agents' working folders (FSEvents). Every
`sensor.started` and `sensor.health` event states `capture_mode =
"userspace"`, and every event it captures carries `completeness =
"best_effort"`: the verifier and the consoles then show a **partial
capture** next to the chain status. What this mode records, and what it
does not:

| | macOS sensor (user space) |
| --- | --- |
| Processes started and ended by agents, with arguments and user | Recorded when they live long enough to be sampled (every 500 ms by default); very short processes are missed |
| Files opened and written by agents | Only files still open when the sensor samples them |
| Files deleted or renamed by agents | Not recorded |
| Network connections of agents | Only connections still open when the sensor samples them |
| Model, MCP and approval events from the SDKs | Recorded (Unix socket) |
| An agent changing the sensor's files | Recorded only if seen open for writing, not prevented |
| Anything stopping or killing the sensor | Not prevented; a stop is recorded, a kill shows as missing heartbeats |

Rights to grant:

- the administrator password at installation;
- keep **Undenia** allowed in *System Settings > General > Login Items &
  Extensions > Allow in the Background* (an MDM profile can enforce it);
- **Full Disk Access** for `/Library/Application Support/Undenia/bin/undenia-sensor`
  is recommended (*System Settings > Privacy & Security*): without it, changes
  in Desktop, Documents, Downloads and other protected folders do not trigger
  an immediate sample.

A system extension based on Apple's Endpoint Security, which records every
process, file operation and tampering attempt, exists in the source tree; it
needs an entitlement that Apple grants on request and is not shipped yet.
Full reference:
[sensor/macos/README.md](https://github.com/undenia/undenia/blob/main/sensor/macos/README.md).

## Linux

Supported kernels: 5.8 and later (tested on 5.15, 6.1 and 6.8), x86_64 and
aarch64, with tracefs mounted (the default with systemd). No kernel headers
or BTF are needed.

1. Install the package. It creates the `undenia` user and the `undenia-sdk`
   group, installs `/etc/undenia/sensor.toml` and the `undenia-sensor`
   systemd service, creates the sensor key and starts the service.
2. Note the sensor id and public key printed at installation (or run
   `sudo undenia-sensor init` again: it only prints them once they exist).
3. Choose where events go in `/etc/undenia/sensor.toml`:

    ```toml
    [upload]
    # Local export, verifiable offline (default)
    mode = "file"
    dir = "/var/lib/undenia/export"

    # Undenia platform, mutual TLS
    # mode = "platform"
    # endpoint = "https://ingest.undenia.com:443"
    # ca_file = "/etc/undenia/tls/ca.pem"
    # cert_file = "/etc/undenia/tls/sensor.pem"
    # key_file = "/etc/undenia/tls/sensor.key"
    ```

4. Check and restart:

    ```sh
    sudo undenia-sensor --config /etc/undenia/sensor.toml check-config
    sudo systemctl restart undenia-sensor
    sudo undenia-sensor health
    ```

5. Let applications send LLM, MCP and approval events through the SDKs: add
   the user that runs the agent to the `undenia-sdk` group.

The sensor recognizes Claude Code, Codex CLI, Cursor Agent, Gemini CLI,
Aider, OpenHands and common Python agent frameworks, and follows every
process they start. For in-house agents, add a rule:

```toml
[[agents.rules]]
id = "my-agent"
name = "In-house agent"
exe_paths = ["/opt/agents/*/bin/agent"]
```

Verify a local export at any time, offline:

```sh
undenia-verify /var/lib/undenia/export/<sensor id>.jsonl
```

The service starts with only the capabilities needed to load its eBPF
programs and drops all of them right after. Run agents as ordinary users:
an agent with root rights could stop the sensor, which the platform then
reports as missing heartbeats. Full reference:
[sensor/linux/README.md](https://github.com/undenia/undenia/blob/main/sensor/linux/README.md).
