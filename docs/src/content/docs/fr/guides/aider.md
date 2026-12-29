---
title: Aider
description: Enregistrer chaque appel de modèle d'Aider en le faisant passer par undenia-gateway, avec un fichier de configuration.
---

[Aider](https://aider.chat) modifie votre code depuis un terminal, en interrogeant un modèle. Faites passer ses appels de modèle par [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) : chacun devient un événement `llm.request` et un événement `llm.response`, observés, chaînés et signés par le gateway. Seuls les hash des prompts et des réponses sont conservés.

Il n'y a rien à installer dans Aider : un fichier de configuration suffit. Testé avec Aider 0.84.0 et 0.86.2, et avec la dernière version chaque semaine.

## Configuration

Le gateway a besoin d'un upstream nommé `openai`, qui détient la clé de votre fournisseur. Créez un jeton par personne ou par machine :

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent aider-alice --name "Aider (alice)"
```

Copiez [`aider.conf.yml`](https://github.com/undenia/undenia/blob/main/integrations/aider/config/aider.conf.yml) vers `~/.aider.conf.yml`, ou vers `.aider.conf.yml` à la racine d'un dépôt, et indiquez l'adresse de votre gateway :

```yaml
openai-api-base: https://gateway.example.com/openai/v1
model: openai/gpt-4.1
weak-model: openai/gpt-4.1-mini
stream: false
analytics-disable: true
```

Donnez ensuite à Aider le jeton du gateway au lieu d'une clé de fournisseur, et utilisez-le comme d'habitude :

```bash
export OPENAI_API_KEY=<jeton du gateway>
aider
```

Gardez le préfixe `openai/` dans le nom des modèles : Aider envoie les autres directement à leur fournisseur. En mode architecte, réglez `editor-model` de la même façon.

## Ce qui est enregistré

| Action d'Aider | Événements Undenia |
| --- | --- |
| un appel de modèle, en streaming ou non | `llm.request` + `llm.response` : modèle, statut, nombre de tokens, hash de la requête et de la réponse |
| un message de commit ou un résumé | la même chose, avec le modèle secondaire |
| un appel refusé par le fournisseur | la même chose, avec son statut HTTP |
| une modification, un commit, une commande lancée avec `/run` | rien côté gateway : le [capteur Undenia](/fr/getting-started/installation/) enregistre les processus et les fichiers sur la machine |

Les événements sont attribués à l'agent du jeton de gateway.

## Pannes du gateway

Si le gateway est arrêté ou refuse le jeton, Aider ne modifie rien : aucun appel ne peut avoir lieu sans être enregistré. Aider réessaie pendant environ une minute avant d'abandonner.

## Empêcher le contournement

La personne qui utilise Aider peut changer sa configuration. Gardez les clés des fournisseurs sur le gateway uniquement et bloquez l'accès direct aux fournisseurs, comme décrit dans [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).

## Limites

- Avec `stream: true`, les appels sont enregistrés sans nombre de tokens : Aider ne le demande pas.
- Aider conserve la conversation en clair dans `.aider.chat.history.md`, dans votre dépôt. Undenia n'y change rien.
