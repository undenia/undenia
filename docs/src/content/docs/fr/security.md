---
title: Sécurité
description: Comment Undenia se protège, et comment signaler une vulnérabilité.
---

Undenia est conçu comme un outil de sécurité, car il tourne avec des droits élevés et son journal est sensible.

## Capteur

- Open source, écrit en Rust, sans port en écoute.
- Tourne comme service système qu'un utilisateur sans droits d'administrateur ne peut ni arrêter, ni déboguer, ni modifier.
- Enregistre chacun de ses arrêts et démarrages dans le journal signé. Un arrêt qu'il ne peut pas enregistrer (processus tué par un administrateur, machine éteinte) apparaît comme une absence de battements de cœur et une perte déclarée.
- Conserve sa clé de signature dans le matériel lorsqu'il est disponible (TPM, Secure Enclave).

## Données

- Les secrets (clés d'API, jetons, mots de passe) sont masqués dès la capture.
- Les contenus volumineux ou sensibles sont stockés à part et seule leur empreinte est chaînée.
- Les contenus capturés sont traités comme des données inertes, jamais exécutés ni interprétés.
- Sur la plateforme hébergée, vous pouvez apporter vos propres clés et votre propre bucket de stockage.

## Versions

- Mises à jour signées, vérifiées avant installation.
- Builds reproductibles, provenance SLSA, signatures Sigstore et nomenclature logicielle (SBOM) à chaque version.

## Signaler une vulnérabilité

Écrivez à **contact@undenia.com** en joignant une description, les étapes pour reproduire, les versions concernées et l'impact observé. N'ouvrez pas de ticket public. Nous accusons réception sous 48 heures, envoyons une première analyse sous 7 jours et coordonnons avec vous le correctif et sa publication.
