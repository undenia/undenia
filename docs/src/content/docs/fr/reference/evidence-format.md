---
title: Format de preuve
description: Résumé du format de preuve Undenia, version 1.
---

Cette page résume le format de preuve Undenia, version 1. Le texte de référence est [`spec/SPEC.md`](https://github.com/undenia/undenia/blob/main/spec/SPEC.md) dans le dépôt open source, en anglais ; tout composant qui produit, stocke ou vérifie une preuve doit le respecter et passer ses vecteurs de test.

:::note[Statut]
Version de travail 1 de la spécification. Elle peut encore évoluer avant la première version.
:::

## Objectifs

1. Toute suppression, insertion, réorganisation ou modification d'un événement enregistré est détectable par quiconque détient le journal et la clé publique du capteur.
2. La vérification ne demande de faire confiance ni à Undenia, ni à l'opérateur de la plateforme, ni au réseau.
3. Des implémentations écrites dans des langages différents produisent des empreintes identiques à l'octet près.

## Primitives

| Usage | Algorithme |
| --- | --- |
| Hachage | SHA-256 |
| Signature | Ed25519 (RFC 8032) |
| Encodage canonique | JSON Canonicalization Scheme (RFC 8785) |
| Données binaires en JSON | base64url sans remplissage |
| Identifiants | UUID v7 |

## Événements

Un événement est un objet JSON qui contient exactement ces membres : `v` (version du format, `1`), `id`, `sensor`, `seq` (position dans la chaîne du capteur, à partir de 0, sans trou), `time` (RFC 3339 en UTC, à la nanoseconde), `kind`, `agent` (`id` et `name`), `data` (contenu propre au type d'événement) et `prev` (empreinte de l'entrée précédente).

L'ordre est défini uniquement par `seq` ; `time` est informatif. Les nombres sont des entiers ; les valeurs décimales s'écrivent sous forme de chaînes pour que chaque langage les encode à l'identique.

## La chaîne

```text
entry_hash(e) = SHA-256( "undenia/v1/entry" || 0x00 || JCS(e) )
```

Le `prev` de chaque événement est l'`entry_hash` de l'événement précédent. Le premier événement d'un capteur a 32 octets nuls comme `prev`.

## Points de contrôle

Le capteur signe la tête de sa chaîne au moins tous les 1 000 événements ou toutes les 10 secondes quand il y a du nouveau, et toujours à l'arrêt. Un point de contrôle contient le capteur, le numéro de séquence, l'empreinte de tête, l'heure, la clé publique et la signature Ed25519. Un vérificateur rejette un point de contrôle qui revient en arrière ou qui contredit un point de contrôle antérieur au même numéro de séquence (détection de bifurcation).

La clé privée du capteur doit résider dans le matériel (TPM 2.0, Secure Enclave ou trousseau du système) et ne quitte jamais la machine.

## Types d'événements

| Type | Ce qu'il enregistre |
| --- | --- |
| `process.exec`, `process.exit` | Un processus lancé (chemin, arguments, utilisateur, répertoire) ou terminé (code) |
| `file.open`, `file.write`, `file.delete`, `file.rename` | Accès aux fichiers |
| `net.connect` | Connexion sortante : protocole, adresse de destination, port et nom d'hôte s'il est connu |
| `llm.request`, `llm.response` | Échange avec un modèle : fournisseur, modèle, jetons, et empreinte du contenu, stocké à part |
| `mcp.call`, `mcp.result` | Appel d'outil MCP et son résultat, par empreinte |
| `approval.requested`, `approval.decided` | Validation humaine d'une action |
| `sensor.started`, `sensor.stopped` | Cycle de vie du capteur : version, machine, système d'exploitation |
| `sensor.key_rotated` | Nouvelle clé du capteur, signée par la clé précédente |
| `sensor.gap` | Événements perdus par le capteur lui-même, et pourquoi |
| `sensor.health` | Processeur, mémoire, tampon et retard d'envoi du capteur |

De nouveaux types peuvent être ajoutés ; les vérificateurs acceptent les types inconnus et les vérifient comme les autres.

## Export et vérification

Un export est un fichier JSON Lines dont chaque ligne est un événement ou un point de contrôle. Le vérificateur regroupe les lignes par capteur, contrôle chaque événement et la chaîne, contrôle chaque signature de point de contrôle, et indique pour chaque capteur la plage de séquences, le nombre d'événements, la dernière séquence signée, chaque coupure et les éventuels événements non signés en fin de journal.

Il se termine en erreur au moindre échec et distingue toujours :

- **falsifié** : une empreinte ou une signature ne correspond pas, ou deux points de contrôle se contredisent ;
- **incomplet** : les derniers événements ne sont pas encore couverts par une signature, ou une coupure a été déclarée.

## Ancrage

La plateforme regroupe les points de contrôle dans un arbre de Merkle (RFC 6962) et ancre sa racine au moins toutes les heures avec OpenTimestamps et une autorité d'horodatage RFC 3161, et en option avec un horodatage qualifié eIDAS. Les preuves sont exportées à côté du journal dans `anchors.jsonl`.

## Transport et versions

Les composants échangent les événements en Protobuf pour l'efficacité, mais les empreintes et les signatures utilisent toujours la forme JSON ci-dessus. La version `v` du format ne change que pour des évolutions incompatibles ; la plateforme accepte la version courante et la précédente.
