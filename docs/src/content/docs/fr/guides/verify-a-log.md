---
title: Vérifier un journal
description: Contrôler vous-même un paquet de preuve, hors ligne, sans faire confiance à personne.
sidebar:
  order: 1
---

N'importe qui peut vérifier un paquet de preuve, sans compte et sans faire confiance à Undenia :

```bash
undenia-verify evidence.jsonl
```

## Essayer sans rien installer

Le dépôt contient des journaux de test. Vérifiez un journal intact, supprimez une ligne, puis vérifiez à nouveau :

```bash
curl -LO https://raw.githubusercontent.com/undenia/undenia/main/spec/vectors/valid-chain.jsonl
undenia-verify valid-chain.jsonl      # INTACT
sed '3d' valid-chain.jsonl > edited.jsonl
undenia-verify edited.jsonl           # TAMPERED, avec l'événement manquant
```

## Lire le résultat

| Résultat | Signification |
| --- | --- |
| `intact` | Chaque événement est chaîné et signé. Rien n'a été modifié, supprimé ni réordonné. |
| `incomplete` | Rien n'a été modifié, mais les derniers événements ne sont pas encore signés, ou le capteur a déclaré des événements perdus. Le rapport les liste. |
| `tampered` | Une empreinte ou une signature ne correspond pas. Le rapport donne le numéro de séquence exact de la première ligne modifiée, supprimée ou déplacée. |

Le vérificateur se termine avec un code non nul dès que le résultat n'est pas `intact` : vous pouvez l'utiliser dans vos scripts et vos pipelines.

## Ce dont le vérificateur a besoin

- le journal exporté (JSON Lines) ;
- les clés publiques des capteurs, incluses dans leurs points de contrôle signés et leurs événements de changement de clé ;
- en option, `anchors.jsonl`, pour contrôler les dates auprès des registres publics.

Le vérificateur est open source. Vous pouvez le lire, le compiler vous-même et comparer le résultat. Voir le [format de preuve](/fr/reference/evidence-format/) pour les règles exactes.
