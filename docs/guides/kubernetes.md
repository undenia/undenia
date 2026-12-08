---
title: Kubernetes
description: Deploy the Undenia sensor on Kubernetes with Helm.
---

The Linux sensor uses eBPF, which runs in the node's kernel. One sensor per node sees every container on it.

```bash
helm repo add undenia https://undenia.github.io/helm-charts
helm install undenia undenia/sensor -n undenia-system --create-namespace
```

Events are enriched with the pod, namespace, labels and service account.

## Recommended hardening

- Run agents in a namespace with the `restricted` Pod Security Standard.
- Use a NetworkPolicy so agent pods can only reach the gateway, never model providers directly.
- Alerting fires if a sensor pod or the DaemonSet disappears.

## Supported environments

| Environment | Supported |
| --- | --- |
| Managed Kubernetes with regular nodes (EKS, GKE, AKS, OVHcloud, Scaleway) | Yes |
| Docker Desktop | Yes, inside its Linux VM |
| AWS Fargate, GKE Autopilot, Cloud Run | No host kernel access; a limited sidecar mode is planned |
| gVisor, Kata Containers | Each sandbox has its own kernel; needs a sensor per sandbox |
