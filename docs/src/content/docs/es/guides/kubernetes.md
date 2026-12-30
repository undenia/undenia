---
title: Kubernetes
description: Capturar todos los contenedores de un clúster con un sensor por nodo.
sidebar:
  order: 3
---

El sensor de Linux utiliza eBPF, que se ejecuta en el núcleo del nodo. Un sensor por nodo ve todos los contenedores de ese nodo, por lo que el sensor se despliega como DaemonSet.

Cada nodo tiene su propio sensor, su identidad y su clave de firma, así que necesita su propio token de registro de un solo uso. Cree un token por nodo, guárdelos en un Secret cuyas claves sean los nombres de los nodos e instale el chart:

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

El chart se instala desde una copia de su repositorio: los charts todavía no están en un registro de Helm. `image.tag` elige la versión del sensor; use la 0.1.2 o una posterior, porque las anteriores no arrancan en los núcleos Linux previos al 6.4 (Ubuntu 22.04, Debian 12).

Con un servidor comunitario autoalojado, indique `upload.mode=community`, las direcciones de su servidor y su autoridad de certificación: consulte la [documentación del chart](https://github.com/undenia/helm-charts/tree/main/charts/undenia-sensor#enrolment). La pasarela y el servidor comunitario tienen [sus propios charts](https://github.com/undenia/helm-charts).

Las imágenes (`ghcr.io/undenia/sensor`, `gateway` y `community-server`) se publican para x86-64 y ARM64 a partir de la versión 0.1.1. Están firmadas con Cosign:

```bash
cosign verify ghcr.io/undenia/sensor:0.1.2 \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity https://github.com/undenia/undenia/.github/workflows/release.yml@refs/tags/v0.1.2
```

Los eventos se enriquecen con el pod, el espacio de nombres, las etiquetas y la cuenta de servicio.

## Refuerzo recomendado

- Ejecute los agentes en un espacio de nombres con el Pod Security Standard `restricted`.
- Use una NetworkPolicy para que los pods de los agentes solo puedan llegar a la pasarela, nunca directamente a los proveedores de modelos.
- Se emite una alerta si desaparece un pod del sensor o el DaemonSet.

## Entornos compatibles

| Entorno | Compatible |
| --- | --- |
| Kubernetes gestionado con nodos normales (EKS, GKE, AKS, OVHcloud, Scaleway) | Sí |
| Docker Desktop | Sí, dentro de su máquina virtual Linux |
| AWS Fargate, GKE Autopilot, Cloud Run | Sin acceso al núcleo del host; está previsto un modo sidecar limitado |
| gVisor, Kata Containers | Cada entorno aislado tiene su propio núcleo y necesita su propio sensor |
