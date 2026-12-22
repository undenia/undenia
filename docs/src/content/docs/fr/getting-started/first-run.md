---
title: Premier lancement en cinq minutes
description: Enregistrer et vérifier votre première session d'agent.
---

1. [Installez Undenia](/fr/getting-started/installation/).
2. Lancez votre agent habituel, par exemple Claude Code. Les agents connus (Claude Code, Codex, Cursor, Copilot, Aider, OpenHands) sont détectés automatiquement.
3. Ouvrez l'icône Undenia de la barre des tâches : l'agent apparaît et ses actions s'affichent en direct.
4. Vérifiez votre journal :

   ```bash
   undenia verify
   ```

   Résultat attendu : `intact`.

## Ce que vous voyez

Chaque ligne de la vue en direct est un événement observé par le capteur : un processus lancé, un fichier écrit, une connexion réseau, une requête à un modèle. Aucune ne vient de l'agent lui-même. Voir [fonctionnement](/fr/concepts/how-it-works/).

## Si le résultat n'est pas `intact`

Le vérificateur vous indique si le journal a été **falsifié** (une empreinte ou une signature ne correspond pas) ou s'il est **incomplet** (les derniers événements ne sont pas encore signés, ou le capteur a déclaré des événements perdus). Voir [vérifier un journal](/fr/guides/verify-a-log/).
