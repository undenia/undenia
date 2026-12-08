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
| Linux (kernel 5.8+) | DEB, RPM | `sudo apt install undenia` or `sudo dnf install undenia` |
| Kubernetes | Helm chart | `helm install undenia undenia/sensor` |

The sensor runs as a system service. Run your agents **without** administrator rights, otherwise they could stop the sensor.
