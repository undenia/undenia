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
| macOS 13+ | Notarized PKG | Run `undenia.pkg`, then allow the system extension |
| Linux (kernel 5.8+) | DEB, RPM | `sudo apt install ./undenia-sensor_<version>_amd64.deb` or `sudo dnf install ./undenia-sensor-<version>.x86_64.rpm` |
| Kubernetes | Helm chart | `helm install undenia undenia/sensor` |

The sensor runs as a system service. Run your agents **without** administrator rights, otherwise they could stop the sensor.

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
