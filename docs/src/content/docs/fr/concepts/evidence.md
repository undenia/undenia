---
title: Preuve
description: Pourquoi un journal Undenia est infalsifiable.
---

Chaque événement contient l'empreinte (hachage SHA-256) du précédent. Modifier, supprimer ou déplacer un seul événement change son empreinte, qui ne correspond plus à celle inscrite dans l'événement suivant : la suite de la chaîne se rompt à cet endroit précis.

Le capteur **signe** régulièrement la tête de sa chaîne avec sa propre clé Ed25519, au moins tous les 1 000 événements ou toutes les 10 secondes, et toujours à l'arrêt. Une signature prouve quel capteur a enregistré les événements et que rien n'a changé depuis.

Les empreintes sont ensuite **ancrées** sur des registres indépendants (Bitcoin via OpenTimestamps, autorités d'horodatage). Une fois ancrée, une empreinte prouve que le journal existait sous cette forme exacte à cette date.

Seules les empreintes sont publiées, jamais vos données.

## Complétude

Une chaîne peut être intacte et pourtant présenter des trous si la capture s'est arrêtée. Undenia rend ces coupures visibles :

- chaque capteur numérote ses événements sans trou ;
- le capteur enregistre lui-même les événements perdus (débordement de tampon, plantage) sous forme d'un événement `sensor.gap` ;
- les battements de cœur révèlent un capteur devenu silencieux.

## Données personnelles

Les contenus volumineux ou sensibles, comme les prompts ou le contenu des fichiers, ne sont jamais placés dans la chaîne. Seule leur empreinte y figure ; le contenu est stocké à part. Une donnée personnelle peut donc être effacée sans casser la chaîne.

Les règles exactes sont dans le [format de preuve](/fr/reference/evidence-format/).
