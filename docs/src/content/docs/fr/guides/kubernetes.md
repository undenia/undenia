---
title: Kubernetes
description: Capturer tous les conteneurs d'un cluster avec un capteur par nœud.
sidebar:
  order: 3
---

Le capteur Linux utilise eBPF, qui s'exécute dans le noyau du nœud. Un capteur par nœud voit tous les conteneurs de ce nœud : le capteur est donc déployé sous forme de DaemonSet.

```bash
helm repo add undenia https://undenia.github.io/helm-charts
helm install undenia undenia/sensor -n undenia-system --create-namespace
```

Les événements sont enrichis avec le pod, l'espace de noms, les labels et le compte de service.

## Durcissement recommandé

- Faites tourner les agents dans un espace de noms soumis au Pod Security Standard `restricted`.
- Utilisez une NetworkPolicy pour que les pods des agents ne puissent joindre que la passerelle, jamais directement les fournisseurs de modèles.
- Une alerte se déclenche si un pod du capteur ou le DaemonSet disparaît.

## Environnements pris en charge

| Environnement | Pris en charge |
| --- | --- |
| Kubernetes managé avec des nœuds classiques (EKS, GKE, AKS, OVHcloud, Scaleway) | Oui |
| Docker Desktop | Oui, dans sa machine virtuelle Linux |
| AWS Fargate, GKE Autopilot, Cloud Run | Pas d'accès au noyau de l'hôte ; un mode sidecar limité est prévu |
| gVisor, Kata Containers | Chaque bac à sable a son propre noyau et demande son propre capteur |
