---
title: Letta
description: Enregistrer chaque appel de modèle et chaque appel d'outil MCP des agents Letta Code en les faisant passer par undenia-gateway, avec deux commandes.
---

[Letta Code](https://docs.letta.com/letta-code/) fait tourner des agents qui gardent une mémoire d'une conversation à l'autre. Faites passer leurs appels de modèle et leurs serveurs MCP par [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) : chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, chaque appel d'outil MCP un événement `mcp.call` et un événement `mcp.result`, observés, chaînés et signés par le gateway. Seuls les hash des contenus sont conservés.

Il n'y a rien à installer dans Letta : deux commandes suffisent. Testé avec Letta Code 0.32.0 et 0.34.129, et avec la dernière version chaque semaine.

## Configuration

Le gateway a besoin d'un upstream nommé `openai`, qui détient la clé de votre fournisseur, et de vos serveurs MCP sous `mcp.servers`. Créez un jeton par personne ou par machine :

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent letta-alice --name "Letta (alice)"
```

Gardez les agents sur votre machine et connectez Letta au gateway :

```bash
export UNDENIA_GATEWAY_TOKEN=<jeton du gateway>
letta backend local
letta connect openai-compatible \
  --base-url https://gateway.example.com/openai/v1 --api-key "$UNDENIA_GATEWAY_TOKEN"
letta --new-agent -m openai-compatible/gpt-4.1
```

Puis, dans `letta`, ajoutez à l'agent chaque serveur MCP du gateway :

```text
/mcp add --transport http records https://gateway.example.com/mcp/records --auth-env UNDENIA_GATEWAY_TOKEN
```

Letta conserve la clé donnée à `letta connect` en clair dans `~/.letta`, lisible par vous seul. C'est le jeton du gateway, jamais une clé de fournisseur : quand il expire, relancez `letta connect` avec un nouveau jeton.

## Ce qui est enregistré

| Action de Letta | Événements Undenia |
| --- | --- |
| un appel de modèle | `llm.request` + `llm.response` : modèle, statut, nombre de tokens, hash de la requête et de la réponse |
| la liste des modèles, lue au démarrage | la même chose, avec le point d'accès `/v1/models` et sans modèle |
| un appel refusé par le fournisseur | la même chose, avec son statut HTTP |
| un appel d'outil MCP | `mcp.call` + `mcp.result` : serveur, outil, issue, hash des arguments et du résultat |
| un outil intégré (shell, fichiers, mémoire) | rien côté gateway : le [capteur Undenia](/fr/getting-started/installation/) enregistre les processus et les fichiers sur la machine |

Les événements sont attribués à l'agent du jeton de gateway.

## Pannes du gateway

Si le gateway est arrêté ou refuse le jeton, l'exécution échoue : aucun appel ne peut avoir lieu sans être enregistré.

## Empêcher le contournement

La personne qui utilise Letta peut connecter un autre fournisseur ou un autre serveur MCP. Gardez les clés des fournisseurs sur le gateway uniquement et bloquez l'accès direct aux fournisseurs, comme décrit dans [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).

## Limites

- Les agents de Letta Cloud ne sont pas couverts : ce sont les serveurs de Letta qui appellent les modèles, hors de portée de votre gateway. Gardez `letta backend local`.
- La mémoire et les conversations des agents restent en clair dans `~/.letta`. Undenia n'y change rien.
- Letta envoie des statistiques d'utilisation à ses auteurs. Définissez `LETTA_CODE_TELEM=0` pour les désactiver.
