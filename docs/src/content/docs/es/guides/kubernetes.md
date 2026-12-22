---
title: Kubernetes
description: Capturar todos los contenedores de un clúster con un sensor por nodo.
sidebar:
  order: 3
---

El sensor de Linux utiliza eBPF, que se ejecuta en el núcleo del nodo. Un sensor por nodo ve todos los contenedores de ese nodo, por lo que el sensor se despliega como DaemonSet.

```bash
helm repo add undenia https://undenia.github.io/helm-charts
helm install undenia undenia/sensor -n undenia-system --create-namespace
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
