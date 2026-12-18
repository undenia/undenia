---
title: Fonctionnement
description: Capteur, passerelle, ingestion, ancrage et vérification.
---

Undenia capture ce que fait un agent depuis des endroits que l'agent ne contrôle pas, puis rend l'enregistrement infalsifiable.

```text
          appels au modèle
  Agent ───────────────► Passerelle ──┐
    ▲                                 │ événements signés
    │ observe                         ▼
  Capteur ── événements signés ──► Ingestion ──► Journal en ajout seul ──► Ancrage public
                                                        │
                                                        └──► Vérificateur
```

1. Le **capteur** observe ce que fait l'agent par le système d'exploitation : processus, fichiers, connexions réseau, accès aux secrets. Il utilise eBPF sous Linux, ETW sous Windows et un relevé en espace utilisateur sous macOS (capture partielle, signalée comme telle), et rattache chaque événement à l'agent grâce à l'arbre des processus.
2. La **passerelle** se place entre l'agent et ses fournisseurs de modèles et ses outils MCP. Elle enregistre les prompts, les réponses, les appels d'outils, les jetons et les coûts. L'agent ne détient qu'une clé de la passerelle, jamais les vraies clés des fournisseurs.
3. Tous deux envoient des événements signés à l'**ingestion**, qui vérifie les signatures, chaîne les événements et les écrit sur un stockage que personne ne peut modifier.
4. Les empreintes du journal sont **ancrées** sur des registres publics, comme Bitcoin via OpenTimestamps, et auprès d'autorités d'horodatage, pour prouver à quelle date le journal existait sous cette forme exacte.
5. Le **vérificateur** contrôle toute la chaîne hors ligne, sans faire confiance à Undenia ni à l'opérateur de la plateforme.

## Ce qui n'est jamais pris pour argent comptant

Ce que l'agent dit de lui-même (sa transcription, ses propres journaux) est un contexte utile, mais jamais la source de vérité. Quand les deux sont disponibles, Undenia affiche le récit de l'agent à côté de ce qui a été observé : les actions déclarées mais jamais exécutées, et celles exécutées mais jamais déclarées, ressortent.
