---
title: Kubernetes
description: Capture every container of a cluster with one sensor per node.
sidebar:
  order: 3
---

The Linux sensor uses eBPF, which runs in the node's kernel. One sensor per node sees every container on it, so the sensor is deployed as a DaemonSet.

Every node has its own sensor, identity and signing key, so each one needs its own single-use enrolment token. Create one token per node, store them in one Secret with the node names as keys, then install the chart:

```bash
kubectl create namespace undenia-sensor
kubectl -n undenia-sensor create secret generic undenia-enroll-tokens \
  --from-literal=node-a=und_enr_… --from-literal=node-b=und_enr_…

git clone https://github.com/undenia/helm-charts
helm install undenia-sensor ./helm-charts/charts/undenia-sensor \
  --namespace undenia-sensor --set image.tag=0.1.2 \
  --set upload.mode=platform --set ingest.endpoint=ingest.undenia.com:443 \
  --set enrollment.enabled=true --set enrollment.url=https://api.undenia.com \
  --set enrollment.existingSecret=undenia-enroll-tokens
```

The chart is installed from a copy of its repository: the charts are not in a Helm registry yet. `image.tag` selects the version of the sensor; use 0.1.2 or later, because earlier versions do not start on Linux kernels before 6.4 (Ubuntu 22.04, Debian 12).

With a self-hosted community server, set `upload.mode=community`, your server's addresses and its CA: see the [chart's documentation](https://github.com/undenia/helm-charts/tree/main/charts/undenia-sensor#enrolment). The gateway and the community server have [their own charts](https://github.com/undenia/helm-charts).

The images (`ghcr.io/undenia/sensor`, `gateway` and `community-server`) are published for x86-64 and ARM64 from version 0.1.1. They are signed with Cosign:

```bash
cosign verify ghcr.io/undenia/sensor:0.1.2 \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity https://github.com/undenia/undenia/.github/workflows/release.yml@refs/tags/v0.1.2
```

Events are enriched with the pod, namespace, labels and service account.

## Recommended hardening

- Run agents in a namespace with the `restricted` Pod Security Standard.
- Use a NetworkPolicy so that agent pods can only reach the gateway, never model providers directly.
- Alerting fires if a sensor pod or the DaemonSet disappears.

## Supported environments

| Environment | Supported |
| --- | --- |
| Managed Kubernetes with regular nodes (EKS, GKE, AKS, OVHcloud, Scaleway) | Yes |
| Docker Desktop | Yes, inside its Linux virtual machine |
| AWS Fargate, GKE Autopilot, Cloud Run | No access to the host kernel; a limited sidecar mode is planned |
| gVisor, Kata Containers | Each sandbox has its own kernel and needs its own sensor |
