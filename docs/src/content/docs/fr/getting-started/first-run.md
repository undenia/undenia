---
title: Premier lancement en cinq minutes
description: Enregistrer et vérifier votre première session d'agent.
---

1. [Installez Undenia](/fr/getting-started/installation/).
2. Lancez votre agent habituel, par exemple Claude Code. Les agents connus (Claude Code, Codex, Cursor, Gemini CLI, Aider, OpenHands) sont détectés automatiquement.
3. Laissez l'agent travailler une minute. Par défaut, le capteur écrit un fichier local, une ligne JSON par événement, dans son dossier d'export :

   | Système | Dossier |
   | --- | --- |
   | Linux | `/var/lib/undenia/export/` |
   | Windows | `C:\ProgramData\Undenia\export\` |
   | macOS | `/Library/Application Support/Undenia/export/` |

4. Vérifiez ce fichier avec `undenia-verify`, fourni dans l'archive de la version. Il faut les droits d'administrateur pour lire le dossier :

   ```bash
   sudo undenia-verify /var/lib/undenia/export/<sensor>.jsonl
   ```

   Résultat attendu : `INTACT`.

## Ce que vous voyez

Chaque ligne du fichier est un événement observé par le capteur : un processus lancé, un fichier écrit, une connexion réseau, une requête à un modèle. Aucune ne vient de l'agent lui-même. Voir [fonctionnement](/fr/concepts/how-it-works/).

## Si le résultat n'est pas `intact`

Le vérificateur vous indique si le journal a été **falsifié** (une empreinte ou une signature ne correspond pas) ou s'il est **incomplet** (les derniers événements ne sont pas encore signés, ou le capteur a déclaré des événements perdus). Voir [vérifier un journal](/fr/guides/verify-a-log/).
