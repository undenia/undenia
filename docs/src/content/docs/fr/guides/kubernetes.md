---
title: Kubernetes
description: Capturer tous les conteneurs d'un cluster avec un capteur par nœud.
sidebar:
  order: 3
---

Le capteur Linux utilise eBPF, qui s'exécute dans le noyau du nœud. Un capteur par nœud voit tous les conteneurs de ce nœud : le capteur est donc déployé sous forme de DaemonSet.

Chaque nœud a son propre capteur, son identité et sa clé de signature : il lui faut donc son propre jeton d'enrôlement à usage unique. Créez un jeton par nœud, rangez-les dans un Secret dont les clés sont les noms des nœuds, puis installez le chart :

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

Le chart s'installe depuis une copie de son dépôt : les charts ne sont pas encore dans un registre Helm. `image.tag` choisit la version du capteur ; prenez la 0.1.2 ou une version ultérieure, car les précédentes ne démarrent pas sur les noyaux Linux antérieurs au 6.4 (Ubuntu 22.04, Debian 12).

Avec un serveur communautaire auto-hébergé, indiquez `upload.mode=community`, les adresses de votre serveur et son autorité de certification : voir la [documentation du chart](https://github.com/undenia/helm-charts/tree/main/charts/undenia-sensor#enrolment). La passerelle et le serveur communautaire ont [leurs propres charts](https://github.com/undenia/helm-charts).

Les images (`ghcr.io/undenia/sensor`, `gateway` et `community-server`) sont publiées pour x86-64 et ARM64 à partir de la version 0.1.1. Elles sont signées avec Cosign :

```bash
cosign verify ghcr.io/undenia/sensor:0.1.2 \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity https://github.com/undenia/undenia/.github/workflows/release.yml@refs/tags/v0.1.2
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
